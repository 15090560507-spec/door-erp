"""Build Weixin render references using the same order matcher as the web workbench."""
import hashlib
import json
import subprocess
from pathlib import Path

from rendering.database import render_db
from weixin_design import part_spec

RULES = Path(__file__).with_suffix(".cjs")
ORDER_KEYS = ("ys", "zmks", "fmks", "zmls", "fmls", "fingerprint_lock", "sel_hys", "has_outer",
              "has_inner", "trim_style_outer", "trim_style_inner", "texture", "frame_style")


def manual_kinds(swatch, design):
    # Explicit references override only their own part. A Weixin swatch also specifies texture.
    blocked = {"颜色", "纹理"} if swatch else set()
    for part in design.parts if design else ():
        role, use = part_spec(part)
        if use == "door-color":
            blocked.add("颜色")
        elif use == "door-texture":
            blocked.add("纹理")
        elif use in {"component", "auto"}:
            if part == "五金":
                blocked.update(("拉手", "锁具", "合页"))
            else:
                blocked.add({"panel": "门扇款式", "frame": "门框", "trim": "门套款式",
                             "hardware": "拉手", "glass": "玻璃"}[role])
    return blocked


def fingerprint(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def match(form, sides, swatch=None, design=None):
    catalog = {a["id"]: a for a in render_db.assets.load() if a.get("active", True)}
    data = {"form": {k: form[k] for k in ORDER_KEYS if k in form}, "sides": sides,
            "assets": [{k: a.get(k) for k in ("id", "category", "name", "tags")} for a in catalog.values()]}
    process = subprocess.run(["node", str(RULES)], input=json.dumps(data), capture_output=True, encoding="utf8",
                             check=True, timeout=8)
    blocked = manual_kinds(swatch, design)
    result = {}
    digests = {}
    for side, slots in json.loads(process.stdout).items():
        selected, missing, duplicates = [], [], []
        for slot in slots:
            if slot["kind"] in blocked:
                continue
            label = slot["kind"] + "「" + slot["value"] + "」"
            ids = slot["ids"]
            if not ids:
                missing.append(label)
                continue
            if len(ids) != 1:
                duplicates.append(f"{label}有 {len(ids)} 张")
                continue
            asset = catalog[ids[0]]
            path = asset.get("filePath")
            if not path or not Path(path).is_file():
                missing.append(label + "文件失效")
                continue
            if path not in digests:
                digests[path] = fingerprint(path)
            selected.append({"id": asset["id"], "kind": slot["kind"], "name": asset["name"],
                             "role": slot["role"], "use": slot["use"], "digest": digests[path]})
        result[side] = {"selected": selected, "missing": missing, "duplicates": duplicates}
    return result


def describe(plan):
    lines = []
    if plan["selected"]:
        lines.append("素材库：" + "、".join(f"{a['kind']}「{a['name']}」" for a in plan["selected"]))
    if plan["duplicates"]:
        lines.append("有同名素材，未选用：" + "、".join(plan["duplicates"]))
    if plan["missing"]:
        lines.append("未匹配：" + "、".join(plan["missing"]))
    return "。\n".join(lines)


def inputs(selected, design, swatch_file):
    extra = design.render_inputs() if design else {}
    if not selected:
        return extra
    order = extra.setdefault("reference_order", [])
    uses = extra.setdefault("reference_uses", [])
    if swatch_file:
        extra["reference_uploads"] = {"panel": [swatch_file]}
        order.append("new:panel:0")
        # The Weixin swatch prompt takes both color and grain. A door-color label forbids grain.
        uses.append("auto")
    # Preserve the user's original image numbers and placement references.
    bindings = {}
    for item in selected:
        bindings.setdefault(item["role"], {"assetIds": []})["assetIds"].append(item["id"])
        order.append("asset:" + item["id"])
        uses.append(item["use"])
    return {**extra, "reference_bindings": bindings}


def verify(selected, request):
    assets = {item.get("assetId"): item for item in request.assets}
    for item in selected:
        asset = assets.get(item["id"])
        if not asset or asset["name"] != item["name"] or fingerprint(asset["filePath"]) != item["digest"]:
            raise ValueError("素材已变化")
