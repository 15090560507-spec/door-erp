"""Keep title-block merchandise names separate from panel geometry."""
import re

STYLES = ["无造型", "大板布局", "两列式布局", "三列式布局", "两横式", "三横式", "H型布局",
          "H+型布局", "圆盘造型", "四边对角线条", "三边对角线条"]
FILLS = ["紫荆花", "钱币款", "流星雨", "四方纳福", "竖条", "斜实虚", "正实虚"]
PANEL_FIELDS = {"back_panel_same_as_front": "反面门板同正面"}
PANEL_CHOICES = {}
PANEL_WIDTHS = set()
for prefix, side in (("", "正面"), ("back_", "反面")):
    PANEL_FIELDS[prefix + "door_panel_style"] = side + "门板样式"
    PANEL_CHOICES[prefix + "door_panel_style"] = STYLES
    for zone, label in zip("abc", ("A锁边", "B中间", "C合页")):
        width = prefix + "panel_three_col_" + zone
        fill = prefix + "panel_fill_" + zone
        PANEL_FIELDS[width] = side + "门板" + label + "区宽"
        PANEL_FIELDS[fill] = side + "门板" + zone.upper() + "区填充"
        PANEL_WIDTHS.add(width)
        PANEL_CHOICES[fill] = FILLS

PANEL_PROMPT = """
商品款式 zmks/fmks 仅填款名，不能拼入门板设置、分区尺寸、填充或拉手。背面即反面。
门板样式用 door_panel_style，反面加 back_ 前缀。三列式即三列式布局，A锁边、B中间、C合页
宽度分别写 panel_three_col_a/b/c，各区填充写 panel_fill_a/b/c，反面各键也加 back_。
背面门板三列式，锁边180，中间板子100mm竖条款：back_door_panel_style 为三列式布局，
back_panel_three_col_a=180，back_panel_three_col_b=100，back_panel_fill_b 为竖条。
未指定的宽度、填充不要猜；正反面不明确或填充位置不明时用 questions 追问。"""

LAYOUT = re.compile(r"门板(?:设置|样式|布局)|[两二三23]列式|锁边\s*\d|中间板子?\s*\d")
BLOCK = re.compile(
    r"(?P<side>正面|背面|反面)\s*门板(?:设置|样式|布局)?\s*[:：]?\s*"
    r"(?P<style>[三3]列式(?:布局)?|两列式(?:布局)?|无造型)"
    r"(?P<detail>.*?)(?=正面|反面|背面|指纹锁|拉手|锁体|门框|[。；;\n]|$)"
)
ZONE = re.compile(
    r"(?P<name>锁边|中间|合页|[ABC]区)(?:区域?|板子?|侧)?(?:宽度?)?\s*[:：]?\s*"
    r"(?P<width>\d+)(?![\d.])\s*(?:mm|毫米)?\s*(?:做|填充|用)?\s*"
    r"(?P<fill>" + "|".join(FILLS) + r")?", re.I
)


def separate_panel_fields(fields, source, questions):
    # Recover labelled settings even when a model returns just one long fmks/zmks.
    for block in BLOCK.finditer(source):
        if re.search(r"不要|取消|别用|不是|不改|如果|假设|[?？]", source):
            break
        back = block["side"] != "正面"
        prefix, key, side = ("back_", "fmks", "[反背]面") if back else ("", "zmks", "正面")
        name = re.search(side + r"款式\s*[:：]\s*([^，,；;。\n]+?)\s*[，,；;。]?\s*$", source[:block.start()])
        if name:
            fields[key] = {"value": name[1], "quote": name[1]}
        elif not re.search(side + "款式", source):
            fields.pop(key, None)
        style = block["style"].replace("3", "三").removesuffix("布局")
        if style.endswith("列式"):
            style += "布局"
        fields[prefix + "door_panel_style"] = {"value": style, "quote": source[block.start():block.end("style")]}
        if style != "三列式布局":
            continue
        for match in ZONE.finditer(block["detail"]):
            zone = {"锁边": "a", "中间": "b", "合页": "c"}.get(match["name"], match["name"][0].lower())
            fields[prefix + "panel_three_col_" + zone] = {"value": match["width"], "quote": match[0]}
            if match["fill"]:
                fields[prefix + "panel_fill_" + zone] = {"value": match["fill"], "quote": match[0]}

    for key in ("zmks", "fmks"):
        item = fields.get(key)
        if isinstance(item, dict) and LAYOUT.search(str(item.get("value"))):
            fields.pop(key)
            questions.append(("正面" if key == "zmks" else "反面") + "款式和门板设置请分别说明。")
