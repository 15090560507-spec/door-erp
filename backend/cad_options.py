"""Canonical CAD options shared by order storage, previews and DXF output."""
import re
import unicodedata


def trim_profiles(width):
    # Section block, offsets from the outside, offsets from the inside (mm).
    return {
        "平包套": ("PBT", (), ()),
        "斜包套": ("XBT", (width / 2,), ()),
        "阶梯包套": ("JTBT", (width / 2,), ()),
        "工字形包套": ("GZXBT", (30,), (30,)),
        "01款包套": ("01BT", (30, width / 2 + 15), (30, width / 2 + 15)),
        "02款包套": ("02BT", (30,), (30,)),
        "03款包套": ("03BT", (20, 40), (30,)),
    }


TRIM_BLOCKS = {name: spec[0] for name, spec in trim_profiles(0).items()}


def normalize_trim(value):
    raw = str(value or "").strip()
    text = "".join(unicodedata.normalize("NFKC", raw).split())
    stem = re.sub(r"(包套|门套)$", "", text)
    if stem in ("工字", "工字型", "工字形"):
        return "工字形包套"
    if stem in ("平", "斜", "阶梯"):
        return stem + "包套"
    number = re.fullmatch(r"(0[123])(?:款|号)?", stem)
    if number:
        return number[1] + "款包套"
    return raw


def normalize_cad_options(data):
    result = dict(data)
    for key in ("trim_style_outer", "trim_style_inner"):
        if key in result:
            result[key] = normalize_trim(result[key])
    for key in ("zmls", "fmls"):
        if isinstance(result.get(key), str):
            value = result[key].strip()
            result[key] = {"标配": "标配拉手", "A1022": "A1022", "A635": "A635"}.get(value.upper(), value)
    return result
