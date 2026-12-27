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


def collect(text, uploads, stored, action, offer):
    """Return a design, the requested action, and any reply that must precede rendering."""
    try:
        design = parse(text)
    except ValueError as exc:
        return None, "", str(exc)
    if not design and stored:
        confirm = text.strip("。！! ") in {"确认", "确认生成效果图", "确认渲染"}
        note = re.fullmatch(r"(?:造型)?要求\s*[:：]\s*(.{1,500})", text, re.S)
        change = note or confirm or action in {"front", "back", "effect", "both", "dark", "light"}
        if not ((uploads and not text) or (not uploads and change)):
            return None, "", ""
        design = Design(**json.loads(stored))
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
    problem = design.append(uploads)
    if problem:
        return design, "", problem
    if not design.ready:
        return design, "", design.waiting()
    return design, design.mode, ""
