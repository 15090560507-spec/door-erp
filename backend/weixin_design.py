"""Collect an ordered, short-lived set of design references for one Weixin draft."""
import base64
import hashlib
import io
import json
import re
from dataclasses import dataclass, field

from fastapi import HTTPException, UploadFile
from starlette.datastructures import Headers

from door_intake import validated_jpeg


PARTS = {
    "自动匹配": ("panel", "auto"),
    "门扇": ("panel", "component"), "门框": ("frame", "component"), "门套": ("trim", "component"),
    "圆盘": ("panel", "disc"), "花件": ("panel", "ornament"), "花枝": ("panel", "ornament"),
    "线条": ("panel", "molding"), "拉手": ("hardware", "component"), "五金": ("hardware", "component"),
    "色板": ("panel", "door-color"), "纹理": ("panel", "door-texture"), "定位图": ("panel", "locator"),
    "玻璃": ("glass", "component"),
}
ALIASES = {"门板": "门扇", "包套": "门套", "盘龙": "圆盘", "圆盘造型": "圆盘",
           "造型线条": "线条", "线条造型": "线条", "颜色": "色板", "简图": "定位图", "定位线稿": "定位图"}
HELP = "选好订单后，发“参考图：3张”自动匹配，或发“参考图：门扇、圆盘、门框、门套”。可选定位图、花枝、线条、玻璃、五金、色板、纹理等，最多 8 张。"


def part_spec(label):
    if label in PARTS:
        return PARTS[label]
    for part in ("门扇", "门框", "门套", "玻璃"):
        if label.startswith(part) and label[len(part):] in ("圆盘", "花枝", "花件", "线条"):
            return PARTS[part][0], PARTS[label[len(part):]][1]
    raise ValueError(HELP)


@dataclass
class Design:
    parts: list[str]
    mode: str = "effect"
    note: str = ""
    images: list[str] = field(default_factory=list)

    @property
    def ready(self):
        return len(self.parts) == len(self.images)

    def append(self, uploads):
        if len(self.images) + len(uploads) > len(self.parts):
            return "图片比指定的用途多，本批未采用。请按顺序发送，或重新指定参考图。"
        try:
            batch = [base64.b64encode(validated_jpeg(url)).decode("ascii") for url in uploads]
        except HTTPException as exc:
            return f"{exc.detail}。本批未采用，请重发。"
        self.images.extend(batch)
        return ""

    def summary(self):
        labels = "、".join(f"{i}.{part}" for i, part in enumerate(self.parts, 1))
        return "参考图：" + labels + (f"\n造型要求：{self.note}" if self.note else "")

    def waiting(self):
        i = len(self.images)
        if self.mode == "unassigned":
            return f"已收到 {i} 张图片，想怎么用？5 分钟内可说“按这些图生成效果图”，也可以按顺序说明用途，或发“按图录入”。"
        return (f"{self.summary()}\n已收 {i}/{len(self.parts)} 张。请在 5 分钟内发第 {i+1} 张「{self.parts[i]}」。"
                "收齐后再确认，不修改订单。")

    def serialize(self):
        return json.dumps(vars(self), ensure_ascii=False, separators=(",", ":"))

    def fingerprint(self):
        return hashlib.sha256(self.serialize().encode()).hexdigest()

    def render_inputs(self):
        files, order, uses = {}, [], []
        for i, (part, encoded) in enumerate(zip(self.parts, self.images), 1):
            role, use = part_spec(part)
            bucket = files.setdefault(role, [])
            order.append(f"new:{role}:{len(bucket)}")
            uses.append(use)
            bucket.append(UploadFile(io.BytesIO(base64.b64decode(encoded)), filename=f"素材{i}-{part}.jpg",
                                     headers=Headers({"content-type": "image/jpeg"})))
        return dict(reference_uploads=files, reference_order=order, reference_uses=uses)


def parse(text):
    """Only explicit, ordered material requests may take over subsequent photo messages."""
    head, *notes = re.split(r"(?:造型)?要求\s*[:：]", text, maxsplit=1)
    note = notes[0] if notes else ""
    head = re.sub(r"\s+", "", head).strip("，,。！!；;")
    if head == "参考图":
        raise ValueError(HELP)
    match = re.fullmatch(r"(?:请|帮我)?(?:按|用)?(?:这单|本单)?参考图[：:](.+)", head)
    if not match:
        match = re.fullmatch(r"(?:正面)?(门板|门扇|门套|门框|圆盘|盘龙|花枝|花件|造型线条)(?:款式)?参考图", head)
    if not match:
        return None
    parts = re.split(r"[、,，;；+＋和]", match[1])
    mode = "effect"
    if parts[-1] in ("生成效果图", "生成正面效果图", "生成正面效果图订单", "生成反面效果图订单", "生成订单效果图"):
        mode = {"生成反面效果图订单": "back", "生成正面效果图订单": "front",
                "生成订单效果图": "front"}.get(parts.pop(), "effect")
    if len(parts) == 1 and re.fullmatch(r"[1-8一二两三四五六七八]张", parts[0]):
        count = parts[0][0].replace("两", "二")
        parts = ["自动匹配"] * (int(count) if count.isdigit() else "一二三四五六七八".index(count) + 1)
    if not 1 <= len(parts) <= 8 or len(note) > 500:
        raise ValueError(HELP)
    labels = []
    for part in parts:
        name = part.removesuffix("款式")
        name = ALIASES.get(name, name)
        part_spec(name)
        labels.append(name)
    return Design(labels, mode, note.strip())


def reference_request(text, count=0):
    """Recognize a picture instruction before the order selector treats its prefix as a name."""
    value = re.sub(r"[\s，,。！!；;：:]+", "", text)
    if (not value or len(value) > 500 or re.search(r"报价|单价|新单|按图录入|取消|不要参考|不参考|别生成|不要生成|不用|暂不|不出图|确认|怎么|查看参考图|参考图进度|[?？]", text)
            or re.match(r"^(?:请|帮我)?(?:按|用)?(?:这单|本单)?参考图\s*[:：]", text)):
        return None, ""
    cue = re.search(r"参考图|参考照片|参考素材|样图|参考(?:门板|门扇|门套|门框|款式|造型|花枝|圆盘|纹理|拉手)|(?:以|参考|参照|照着|按照?|用|照|仿照|根据|跟).{0,16}?"
                    r"(?:图片|照片|这张|这些图|这几张|这个图|上图|下图|图[一二123]|发的图|图来|图生成|图出)|"
                    r"(?:这张图|图片|刚发的图|如图|效果图|张图).{0,6}参考", value)
    if not cue or not (count or re.search(r"效果图|渲染|出图|参考图|款式|造型|做参考|作参考|当参考|参考门框|参考门套|参考拉手|参考纹理", value)):
        return None, ""
    if re.search(r"色板|色卡|色样|颜色|配色", value) and not re.search(r"款式|造型|纹理|花枝|线条|盘龙|圆盘", value):
        return None, ""
    prefix = re.split(r"正面|背面|反面|正反面|双面|效果图|渲染图|订货单|订单|门扇|门板|门套|门框|款式|造型|花枝|圆盘|盘龙|线条|纹理|拉手|五金|玻璃", value[:cue.start()], 1)[0]
    prefix = re.sub(r"^(?:麻烦|请)?你?(?:帮我|给我|给|把|为|我要|我想)?(?:直接|重新|再)?(?:生成|出|做|画)?(?:一?[张份个])?", "", prefix)
    prefix = re.sub(r"(?:这单|这张|这个|当前|本单|刚才|刚刚|上面|下面|我|给你|发你?|上传|提供|的|用|按|照|根据|参照|参考|一下|来|做|生成|出|了|要|请|帮我|给我|[一二两三四五六七八1-8]张)+$", "", prefix)
    tail = re.search(r"(?:给|为)(?!的|参考|你|我)(.+?)的?(?:做|生成|出|渲染)", value[cue.end():])
    if not prefix and tail and tail[1] not in {"我", "这单", "当前", "本单"}:
        prefix = tail[1]
    named = re.search(r"(?:生成|做|出)(?:一?[张份个])?(.{1,60}?)的(?:正面|反面|背面)?(?:订单|效果图|渲染图)", value)
    if not prefix and named and named[1] not in {"对应", "相同", "类似", "一样", "这单", "当前", "本单", "一样风格"}:
        prefix = named[1]
    if not prefix and re.search(r"老板|先生|女士|师傅", value):
        return None, ""
    mode = "front" if re.search(r"订单|订货单|线稿", value) else "effect"
    if re.search(r"正反面|双面|正面和?[反背]面", value):
        mode = "both"
    elif re.search("反面|背面", value):
        mode = "back"
    labels = [ALIASES.get(s, s) for s in re.findall(
        r"门板|门扇|门框|门套|包套|圆盘|盘龙|花枝|花件|线条|拉手|五金|纹理|玻璃", value)]
    number = re.search(r"([1-8一二两三四五六七八])张(?:参考图|图|照片|素材)", value)
    if number:
        n = number[1].replace("两", "二")
        count = int(n) if n.isdigit() else "一二三四五六七八".index(n) + 1
    count = count or 1
    if len(labels) != count:
        labels = ["自动匹配"] * count
    return Design(labels, mode, text[:500]), prefix


def stage(uploads, earlier=(), single=None):
    """Keep a short burst together until the sender distinguishes OCR from design references."""
    images = list(earlier)
    if single:
        images.append(base64.b64encode(single).decode("ascii"))
    if len(images) + len(uploads) > 3:
        return None, "", "未使用本组图片。按图录入最多 3 张，出图请先说参考图数量，再按顺序发图。"
    draft = Design(["自动匹配"] * (len(images) + len(uploads)), mode="unassigned", images=images)
    problem = draft.append(uploads)
    return (None, "", problem) if problem else (draft, "", draft.waiting())


def collect(text, uploads, stored, action, offer, request=None, staged=None):
    """Return a design, the requested action, and any reply that must precede rendering."""
    try:
        design = request or parse(text)
    except ValueError as exc:
        return None, "", str(exc)
    if design and not uploads and staged:
        design.images.append(base64.b64encode(staged).decode("ascii"))
    existing = Design(**json.loads(stored)) if stored else None
    if existing and existing.mode == "unassigned":
        if uploads and not text:
            return stage(uploads, earlier=existing.images)
        if not design and action in {"effect", "front", "back", "both"}:
            design = Design(existing.parts, action)
        if not design and (action == "confirm" or text.strip() == "确认"):
            return existing, "", existing.waiting()
        if design and not uploads:
            if design.parts == ["自动匹配"]:
                design.parts = existing.parts
            if len(existing.images) > len(design.parts):
                return existing, "", "请按顺序说明每张图的用途。\n" + existing.waiting()
            design.images = existing.images
        existing = None
    if not design and existing:
        confirm = text.strip("。！! ") in {"确认", "确认生成效果图", "确认渲染"}
        note = re.fullmatch(r"(?:造型)?要求\s*[:：]\s*(.{1,500})", text, re.S)
        change = note or confirm or action in {"front", "back", "effect", "both", "dark", "light"}
        if not ((uploads and not text) or (not uploads and change)):
            return None, "", ""
        design = existing
        if confirm and design.ready and ":refs-" in offer:
            return design, "confirm", ""
        if note:
            design.note = note[1]
        if action == "both":
            return design, "", "请分别指定正面和反面的素材。先发“生成正面效果图订单”或“生成反面效果图订单”。"
        if action in ("front", "back", "effect"):
            design.mode = action
        if action in ("dark", "light") and design.ready:
            return design, action, ""
    if not design:
        return None, "", ""
    if design.mode == "both":
        return None, "", "请分别指定正面和反面的素材。本次未出图。"
    problem = design.append(uploads)
    if problem:
        return design, "", problem
    if not design.ready:
        return design, "", design.waiting()
    return design, design.mode, ""
