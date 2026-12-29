"""Bounded edits to one quotation snapshot, never to the production order."""
import re
import unicodedata
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from cn2an import cn2an
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class NewLine(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    label: str = Field(default="", max_length=180)
    price: float = Field(ge=0, le=9999999.99)
    quantity: float | None = Field(default=None, gt=0, le=99999)
    unit: str = Field(min_length=1, max_length=4)


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    op: Literal["set", "add", "remove", "doors", "size", "area", "framePlusTrim", "outerArea", "rename", "notice", "regroup"]
    sources: list[str | int] | None = Field(default=None, min_length=1, max_length=12)
    items: list[NewLine] | None = Field(default=None, min_length=1, max_length=12)
    target: str = Field(default="", max_length=80)
    price: float | None = Field(default=None, ge=0, le=9999999.99)
    quantity: float | None = Field(default=None, gt=0, le=99999)
    width: int | None = Field(default=None, gt=0, le=99999)
    height: int | None = Field(default=None, gt=0, le=99999)
    unit: str = Field(default="", max_length=4)
    label: str = Field(default="", max_length=180)
    row: int | None = Field(default=None, ge=1, le=30)


@dataclass(eq=False)
class Revision:
    text: str
    edits: list[Edit]
    answer: int | None = None
    semantic: bool = False
    prior: str = ""
    visible_rows: tuple = ()


class NeedDetail(ValueError):
    pass


class UnknownItem(NeedDetail):
    pass


class NeedRow(NeedDetail):
    """Only one operation still needs a row from the same quotation."""

    def __init__(self, message, options):
        super().__init__(message)
        self.options = options


@dataclass(eq=False)
class SpecifiedQuote:
    """An explicit list replaces billable extras, not the production order."""
    rate: float = 0
    items: tuple = ()
    question: str = ""


OTHERS = re.compile(r"(?:其他|其它|其余|别的|剩下)(?:的)?(?:项目|配件|费用|明细)?(?:一律|都|就|全部)?"
                    r"(?:不需要|不用|不要|不再|不必|无需|不|别)(?:再|单独|另外)?(?:报价|计价|收费|收钱|计算|报|算|计)(?:了)?")
ONLY = re.compile(r"(?:只|仅)(?:需要)?(?:报价|计算|收取|报|算|计)(?:以下|这几项|这两项)?")
SQM = r"(?:平方米|平米|平方|平|m2)"
AMOUNT = r"([0-9]{1,7}(?:\.[0-9]{1,2})?)"
PRICE_WORD = r"(?:的?单价|的?价格|报价)?(?:改成|改为|调整为|按|算|收|为|是|:)?"
DOOR_RATE = re.compile(
    rf"(?:门体|整门|主门|门价|门板|门)?{PRICE_WORD}(?:每{SQM}{PRICE_WORD}[¥￥]?{AMOUNT}元?|"
    rf"[¥￥]?{AMOUNT}元?(?:/|每|一)?{SQM})")
SET_RATE = re.compile(
    rf"(?<![\d.])(?:一起|打包|组合|合起来|合并)?(?:合计|总共|一共|共)?{PRICE_WORD}"
    rf"(?:(?:每套|一套){PRICE_WORD}[¥￥]?{AMOUNT}元?|[¥￥]?{AMOUNT}元?(?:/|每|一)套)$")
ITEM_QUESTION = "门体每平方米多少钱？配件是合计一套还是分别计价？可说“门体每平1500，拉手和锁合计2000元一套，其他不报”。"


def quote_text(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).replace("M2", "m2").strip("。,!;.")


def specified_hint(text):
    value = quote_text(text)
    return bool(len(value) <= 600 and (OTHERS.search(value) or ONLY.search(value))
                and re.search(r"\d", value) and re.search(r"单价|每平|元/平|\d元?(?:每|/|一)?" + SQM, value)
                and not re.search(r"新单|新订单|效果图|线稿|取消报价|确认报价", value))


def specified_quote(text, *, names=None):
    """Match complete clauses, including spoken units. AI may identify names, never prices."""
    value = quote_text(text)
    if not specified_hint(value):
        return None
    value = ONLY.sub("", OTHERS.sub("", value)).strip(",;:。")
    if re.search(r"分别|各自|各按|各算|各收|各每|每样|各\d", value):
        return SpecifiedQuote(question="配件是合计一套，还是分别计价？分别计价请逐项写，例如“拉手每套800，锁每套1200，其他不报”，并带上门体单价。")
    if BAD.search(value) or re.search(r"不|别|无须|是否|先别|差价|折扣|优惠|门框面积|分开算|另算|含税|总价", value):
        return SpecifiedQuote(question="还没试算。请核对本次需要计价的项目、单价和单位。")
    value = re.sub(r"^(?:请|麻烦)?(?:帮我|给我|给|为)?(?:这单|本单|当前订单|这个单子)?的?"
                   r"(?:生成|出|做)?(?:报价单(?!价)|报价|报个价)?[,;:]?", "", value)
    rate, items = None, []
    # A missing pause after the square-metre rate is common in speech transcripts.
    first = DOOR_RATE.match(value)
    if first and first.end() < len(value) and value[first.end()] not in ",;。":
        value = value[:first.end()] + "," + value[first.end():]
    for part in filter(None, re.split(r"[,;。]+", value)):
        door = DOOR_RATE.fullmatch(part)
        if door and rate is None:
            rate = float(door[1] or door[2])
            continue
        fee = SET_RATE.search(part)
        if not fee:
            return None
        label = re.sub(r"^(?:另外|再加|加上|另加|再把|把|和)", "", part[:fee.start()]).rstrip("的")
        # Never shorten a bundle to its last component, even if the model suggests it.
        if names is not None and (len(names) <= len(items) or label != names[len(items)]):
            return None
        if (not re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9、+（）()]{1,80}", label)
                or re.search(r"报价|门体|单价|每平|一套|[两二三四五六七八九0-9]套|\d元|\d{4}|客户|订单|老板|先生|女士|每樘|[+]$", label)
                or any(item["productName"] == label for item in items)):
            return None
        items.append(dict(productName=label, quantity=1, unit="套", unitPrice=float(fee[1] or fee[2]),
                          pricingRole="", category="配件"))
    if not rate or len(items) > 12 or (names is not None and len(names) != len(items)):
        return None
    return SpecifiedQuote(rate, tuple(items))


HINT = "可说“第2项单价改为100，数量改为2套”“加安装费200元”“去掉第3项”“计价尺寸改为1800×2300”或“按门框面积，门套另算每平500”。"
NUM = r"\d+(?:\.\d+)?"
CHANGE = r"(?:改成|改为|调至|调到|改到|调整为|换成|设为|按|算|改|为|是|:)?"
ROW = r"第?\d{1,3}(?:项|行|条)"
UNIT = r"套|个|只|对|把|副|付|件|项|米|樘|扇|支|根|次|组|块|平米|平方米|平方|平|m2"
REMOVE = r"去掉|删除|删掉|移除|不计价|不算了|拿掉"
ROW_START = rf"(?:然后|再|另外)?(?:把|将)?(?:{REMOVE})?(?:{ROW}|\d{{2}}(?!\d))"
BAD = re.compile(r"不改|不用改|不要改|别改|(?:不要|不用|别|不)(?:删|去掉|移除|拿掉)|不加|别加|如果|假如|暂不|取消|确认|怎么|如何|是否|[?？]|负|[-−~%]|万|千元")


def normalize_count(match):
    return str("一二三四五六七八九十".index(match[0].replace("两", "二")) + 1)


def compact(text):
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).lower()).strip("。,!;.")
    # Normalize simple spoken row numbers and quantities, not names or guessed money amounts.
    return re.sub(r"(?<![十百千万])[一二两三四五六七八九十](?=项|条|行|樘|套|把|个|对|副|支|件|组|块)",
                  normalize_count, text)


def likely(text, has_quote):
    s = compact(text)
    if re.search(r"新单|查看报价单|确认报价|取消报价|不报价|不要报价|效果图|线稿", s):
        return False
    if re.search(rf"单樘明细|报价明细|{ROW}|计价(?:宽|高|面积|尺寸)|(?:门套|包套).{{0,8}}(?:单价|另算|分开)|门框面积|按外围面积", s):
        return True
    if has_quote and re.search(rf"^(?:把|将)?\d{{2}}(?:单价|价格|数量|改|{REMOVE})|^(?:{REMOVE})\d{{2}}", s):
        return True
    if re.search(r"门套宽|包套宽|门框宽|门框高|门扇厚|生产尺寸|开向|图纸|订单参数|款式改", s):
        return False
    if re.search(r"(?:修改|调整|改一下|改下|改改|改).{0,3}报价单|报价单.{0,10}(?:改|加|删|去掉|备注)", s):
        return True
    return bool((has_quote or "报价" in s) and (
        re.search(r"(?:合页|拉手|锁|五金|包套|门套|包装|木箱|门体|配件|运费|安装费|明细|门价|樘数|订购数量|备注).{0,12}(?:单价|改|调|加|按|算|元|删除|去掉|不要|不计|不算|免费|\d)", s)
        or re.search(r"(?:加上|增加|新增|另加|加收|去掉|删掉|删除|移除|减掉|取消收取|加).{1,16}(?:费|拉手|合页|锁|包装|木箱|配件|五金|门套|包套|元)", s)))


def parse(text):
    """Fast path for unambiguous commands. Leave the entire sentence to AI on any mismatch."""
    # Keep a pause before a new numbered edit, but not between a row, its name and its price.
    normalized = unicodedata.normalize("NFKC", text)
    normalized = re.sub(rf"(?<![把将第])\s+(?={ROW_START}[^,;、。\n]*?(?:单价|价格|数量|改|{REMOVE}))",
                        ",", normalized.strip())
    s = compact(normalized)
    if BAD.search(s) or len(s) > 600:
        return []
    note = re.fullmatch(r"(?:请|帮我)?(?:把|将)?(?:这单的?)?(?:报价单?的?)?(?:备注|说明|须知)\s*(?:改成|改为|换成|写上|写成|[:：])\s*(.+)", text)
    if note:
        return [Edit(op="notice", label=note[1])]
    s = re.sub(r"^(?:请|麻烦)?(?:帮我|给我)?(?:把|将)?(?:这单的?)?(?:报价单?的?)?(?:单樘明细|明细)?(?:里的?|中|:)?", "", s)
    if re.fullmatch(r"(?:改为|改成|按|改按)?外围面积(?:计价|算|报价)?", s):
        return [Edit(op="outerArea")]
    basis = re.fullmatch(rf"(?:改按|改为按?|按)?门框面积(?:算|计价)?[,]?(?:门套|包套)(?:另算|分开算|单价)?(?:每平(?:方)?)?{CHANGE}({NUM})(?:元)?(?:/平(?:方)?)?", s)
    if basis:
        return [Edit(op="framePlusTrim", price=float(basis[1]))]
    s = re.sub(rf"((?:{ROW}|\d{{2}})[^,;、。]*?(?:{REMOVE}))(?={ROW_START})", r"\1,", s)
    result = []
    for clause in re.split(r"[,;、。]+", s):
        clause = re.sub(r"^(?:再|然后|另外)?(?:把|将)?", "", clause)
        same_rate = re.fullmatch(rf"(?:单价|每({UNIT})){CHANGE}({NUM})(?:元|块)?", clause)
        if same_rate and result and result[-1].op == "set" and result[-1].price is None:
            result[-1] = Edit.model_validate({**result[-1].model_dump(), "price": float(same_rate[2]),
                                               "unit": same_rate[1] or result[-1].unit})
            continue
        size = re.fullmatch(rf"计价尺寸{CHANGE}(\d+)[x×*](\d+)(?:mm|毫米)?", clause)
        area = re.fullmatch(rf"(?:门体)?计价面积{CHANGE}({NUM})(?:平米|平方|平方米|m2|平)?", clause)
        doors = re.fullmatch(rf"(?:订购数量|樘数|报价数量){CHANGE}(\d+)樘?", clause)
        remove = re.fullmatch(rf"(?:{REMOVE}|减掉)(.+)|(.+?)(?:{REMOVE})", clause)
        add = re.fullmatch(rf"(?:加收|增加|新增|另加|加上|加)([^\d,]+?)(?:单价)?({NUM})元?(?:/({UNIT}))?", clause)
        qty = re.fullmatch(rf"(.*?)数量{CHANGE}({NUM})({UNIT})?", clause) or re.fullmatch(
            rf"(.+?)(?:改成|改为|调到|换成|算|改)(\d+)(套|个|只|对|把|副|件|支|根|次|组|块)", clause)
        rate = re.fullmatch(rf"(.+?)(?:的?单价|价格|每套|每平(?:方)?)?{CHANGE}({NUM})元?(?:/({UNIT}))?", clause)
        if size:
            result.append(Edit(op="size", width=int(size[1]), height=int(size[2])))
        elif area:
            result.append(Edit(op="area", quantity=float(area[1])))
        elif doors:
            result.append(Edit(op="doors", quantity=int(doors[1])))
        elif remove:
            if re.search(rf"单价|价格|数量|改为|改成|{REMOVE}", remove[1] or remove[2]):
                return []
            result.append(Edit(op="remove", target=remove[1] or remove[2]))
        elif add:
            result.append(Edit(op="add", label=add[1], price=float(add[2]), unit=add[3] or "项"))
        elif qty and (qty[1] or (result and result[-1].op in ("set", "add"))):
            if not qty[1]:
                result[-1] = Edit.model_validate({**result[-1].model_dump(), "quantity": float(qty[2]),
                                                   "unit": qty[3] or result[-1].unit})
            else:
                result.append(Edit(op="set", target=qty[1], quantity=float(qty[2]), unit=qty[3] or ""))
        elif rate and re.search("单价|价格|改|调|元|每平|每套", clause) and rate[1] not in ("单价", "数量"):
            if re.search("加|减|涨|降|优惠|不|不要|从|原来|差价|折扣|多收|少收|合计|小计", clause):
                return []
            if re.search(rf"另算|分开|另计|备注|说明|须知|名称|计价|尺寸|面积|{REMOVE}|单价|价格|改为|改成", rate[1]):
                return []
            result.append(Edit(op="set", target=rate[1], price=float(rate[2]), unit=rate[3] or ""))
        else:
            return []
    return result


def direct(text):
    try:
        return parse(text)
    except (ValidationError, ValueError):
        return []


def unit(value):
    if value == "付":
        return "副"
    return "m2" if compact(value) in ("平", "平方", "平米", "平方米", "m2") else value


def numeric_evidence(revision, units=()):
    """Separate identifiers and operation counts from billable values, preserving multiplicity."""
    classifiers = "|".join([UNIT, *(re.escape(u) for u in units if u)])
    raw = unicodedata.normalize("NFKC", revision.text).lower()
    # A space between two amounts must not create a new number.
    raw = re.sub(r"(?<=\d)\s+(?=\d)", ",", raw)
    raw = re.sub(r"\s+", "", raw)
    raw = re.sub(r"(?<![十百千万])[一二两三四五六七八九十](?=项|条|行)", normalize_count, raw)
    for edit in revision.edits:
        for name in (edit.target, edit.label):
            if name:
                literal = compact(name)
                pattern = (r"(?<!\d)" if literal[:1].isdigit() else "") + re.escape(literal)
                if literal[-1:].isdigit():
                    pattern += r"(?!\d)"
                raw = re.sub(pattern, " ", raw, count=1)

    def spoken(match):
        value = match[0]
        # The trailing classifier in a spoken rate is not part of the amount.
        if (re.search(r"[百千万][一二两三四五六七八九]?一$", value)
                and re.match(classifiers, raw[match.end():])):
            value = value[:-1]
        try:
            return " " + str(cn2an(value, "normal")) + " "
        except (KeyError, IndexError, ValueError):
            raise NeedDetail("有一处中文数值无法核对，请确认金额或数量。") from None

    if re.search(r"\d\s*[万千]", raw):
        raise NeedDetail("金额里有混合写法，请确认完整数值。")
    raw = re.sub(r"(?:[零〇一二两三四五六七八九]+[十百千万]|十)[零〇一二两三四五六七八九十百千万]*(?:点[零一二三四五六七八九]+)?",
                 spoken, raw)
    if re.search(r"[-−负]\s*\d|\d\s*[%~]|[~～]", raw):
        raise NeedDetail("请核对数值，不能把差额、范围或折扣直接当作单价。")
    values = []
    additions = sum(e.op == "add" for e in revision.edits)
    # Never compact the sentence again: adjacent numerals can belong to different roles.
    evidence = re.sub(r"m2(?!\d)", " ", raw)
    for token in re.finditer(rf"{NUM}|[一二两三四五六七八九](?={classifiers})", evidence):
        suffix = evidence[token.end():].lstrip()
        if not token[0].isdigit() and "." not in token[0]:
            n = int(normalize_count(token))
            if n == 1 and not any(e.quantity == 1 for e in revision.edits):
                continue  # A single spoken unit is often the denominator of a rate.
            values.append((n, "quantity"))
            continue
        n = float(token[0])
        if (suffix.startswith(("项", "行", "条")) and additions and n == additions
                and not evidence[:token.start()].endswith("第")):
            # A count of line items is independent of how many units each line bills.
            continue
        monetary = suffix.startswith(("元", "/", "每")) or evidence[:token.start()].rstrip().endswith("¥")
        values.append((n, "price" if monetary else "number"))
    return values


def check(revision, rows=(), *, inherited=None):
    s = compact(revision.text)
    if not revision.edits or len(revision.edits) > 12 or len(s) > 600:
        raise NeedDetail("请说明要改哪一项和改后的值。")
    if not revision.semantic and BAD.search(s):
        raise NeedDetail("请说明要改哪一项和改后的值。")
    # The quote is authoritative for existing billing units. New units must also occur in the message.
    units = {row.get("unit") for row in rows if row.get("unit")}
    units.update(e.unit for e in revision.edits if e.op == "add" and e.unit in s
                 and re.fullmatch(r"[\u4e00-\u9fff]{1,4}", e.unit))
    numbers = numeric_evidence(revision, units)
    words = s + "\n" + compact(revision.prior)
    if revision.semantic and re.search(r"(?:不要|不用|别|先不|暂不)(?:再)?(?:删|加|去掉|拿掉)|负\d", s):
        raise NeedDetail("涉及不执行的要求，请核对哪些项目保持原样。")
    for index, change in enumerate(revision.edits):
        op = change.op
        if op == "regroup":
            raise NeedDetail("请用智能对话核对重组项目。")
        allowed = {"add": {"price", "label", "quantity", "unit"}, "set": {"target", "price", "quantity", "unit"},
                   "remove": {"target"}, "doors": {"quantity"}, "area": {"quantity"},
                   "size": {"width", "height"}, "framePlusTrim": {"price"}, "outerArea": set(),
                   "rename": {"target", "label"}, "notice": {"label"}}[op]
        args = {k for k, v in change.model_dump().items() if k not in ("op", "row") and v is not None and v != ""}
        if change.row is not None and (op not in {"remove", "set", "rename"} or not revision.semantic):
            raise NeedDetail("行号只用于已有行，新增项会自动排在末尾。")
        if op == "add" and change.label and change.price is None:
            raise NeedDetail(f"“{change.label}”的单价是多少？")
        required = allowed - ({"quantity", "unit"} if op == "add" else {"price", "quantity", "unit"} if op == "set" else set())
        from_rows = (inherited or {}).get(index, ())
        if "label" in from_rows:
            required = required - {"label"}
        custom_unit = revision.semantic and change.unit in units and (change.unit in s or "unit" in from_rows)
        if (not required <= args <= allowed or (op == "set" and not args.intersection({"price", "quantity"}))
                or compact(change.label) not in (words if op == "add" else s) or compact(change.target) not in words
                or (change.unit and not custom_unit and (not re.fullmatch(UNIT, change.unit) or
                    (change.unit != "项" and compact(change.unit) not in s and unit(change.unit) != "m2")))
                or any(c in change.label for c in "\r\n") or change.label.lstrip().startswith(("=", "+", "@"))
                or (change.label and not change.label.strip())):
            raise NeedDetail("请用明细里的名称或行号指定项目，并写清要改的数值。")
        for key in ("price", "quantity", "width", "height"):
            v = getattr(change, key)
            if v is not None:
                if (v, key) in numbers:
                    numbers.remove((v, key))
                elif (v, "number") in numbers:
                    numbers.remove((v, "number"))
                else:
                    if op == "add" and key == "quantity" and v == 1:
                        continue  # Same as the server's default for an omitted quantity.
                    raise NeedDetail("没有核对到对应的原文数值。")
        if change.price is not None and round(change.price, 2) != change.price:
            raise NeedDetail("单价最多保留两位小数。")
        if change.quantity is not None and round(change.quantity, 4) != change.quantity:
            raise NeedDetail("数量或面积最多保留四位小数。")
        if (change.price is not None and re.search(r"降价|涨价|优惠|减价|多收|少收|便宜|打折|加价|下调|上调", s)
                and not re.search(r"调到|调至|改成|改为|调整为", s)):
            raise NeedDetail("请写明调整后的单价，不能把差额当单价。")
        if revision.semantic:
            continue  # Intent comes from the model; the ERP verifies the proposed data.
        evidence = {"add": "新增|加|补|另收", "remove": "删|去掉|移除|减掉|不要|不算|不计|拿掉",
                    "doors": "樘|订购数量", "area": "面积|平方|平米|m2", "size": "尺寸|宽|高",
                    "framePlusTrim": "门框面积|分开|分算|另算|另计", "outerArea": "外围",
                    "rename": "改|换|名称", "notice": "备注|说明|须知", "set": "单价|数量|改|调整|按|算|元|价格|收|每"}
        if not re.search(evidence[op], s):
            raise NeedDetail("没有核对到这项修改要求。")
    if numbers:
        raise NeedDetail("还没有核对到用途的数值：" + "、".join(f"{v:g}" for v, _ in numbers) + "。")


def row_index(target, rows):
    key = compact(target).removesuffix("的")
    number = re.fullmatch(rf"({ROW}|\d{{2}}(?!\d))[:号]?(.*)", key)
    if number:
        key = number[2]

    def matches(row):
        if key in ("门体", "门", "门价", "主门", "门板"):
            return row.get("pricingRole") == "mainDoor"
        return key.replace("包套", "门套") in compact(row["productName"]).replace("包套", "门套")

    if number:
        n = int(re.search(r"\d+", number[1])[0])
        if not 1 <= n <= len(rows):
            raise NeedDetail(f"这份报价只有 {len(rows)} 项，没有找到 {n:02d}。")
        if key and not matches(rows[n-1]):
            raise NeedDetail(f"{n:02d} 是“{rows[n-1]['productName']}”，与“{key}”不符。")
        return n-1
    if key:
        found = [i for i, r in enumerate(rows) if matches(r)]
        if len(found) == 1:
            return found[0]
        if found:
            raise NeedDetail("“" + target + "”匹配多项：" + "、".join(f"第{i+1}项" for i in found) + "。请指定行号。")
    raise UnknownItem(f"没有找到“{target}”。请核对行号，新增项目请说名称和单价。")


def row_answer(text, options):
    value = re.sub(r"^(?:我说的是|说的是|应该是|改的是|改成|改为|改|选|就是|是)", "", compact(text))
    match = re.fullmatch(r"第?(\d{1,2})(?:项|行|条|号|个)?(?:的)?", value)
    if match:
        return int(match[1])
    value = re.sub(r"(?:那项|那行|那个|的单价|的价格)$", "", value)
    if len(value) >= 2 and not value.isdigit():
        found = [int(n) for n, label in options.items() if value in compact(label)]
        if len(found) == 1:
            return found[0]
        if found:
            return 0
    return None


# A copied line is evidence of which row the user means, never of a new price.
_FORMULA = re.compile(
    rf"(?<![\d.])(?P<qty>{NUM})\s*(?P<unit>[\u4e00-\u9fffA-Za-z²0-9]{{1,4}})\s*[×*xX]\s*"
    rf"(?P<rate>{NUM})\s*元\s*/\s*(?P<per>[\u4e00-\u9fffA-Za-z²0-9]{{1,4}})\s*=\s*(?P<amount>{NUM})\s*元")


def _check_formula(match):
    qty, rate, amount = (Decimal(match[k]) for k in ("qty", "rate", "amount"))
    if (unit(match["unit"]) != unit(match["per"]) or qty > 99999 or rate > 9999999.99
            or (qty * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP) != amount):
        raise NeedDetail("数量、单位、单价和小计对不上，请核对这一行。")
    return qty, rate


def source_index(source, rows):
    target = str(source)
    if len(target) > 80:
        raise NeedDetail("原项目名称过长，请用行号指定。")
    if target.isdigit():
        if len(target) > 3:
            raise NeedDetail("请核对原明细的行号。")
        target = f"第{int(target)}项"
    return row_index(target, rows)


def _verified_input(revision, rows):
    """Reduce a regroup to its evidence obligations, keeping originals for atomic application."""
    text = unicodedata.normalize("NFKC", revision.text)
    copied = set()
    if _FORMULA.search(text):
        for i, row in enumerate(rows, 1):
            name = re.escape(unicodedata.normalize("NFKC", row["productName"]))
            prefix = re.compile(rf"(?<!\d){i:02d}\s+{name}\s+")
            header = prefix.search(text)
            formula = header and _FORMULA.match(text, header.end())
            if not formula:
                continue
            qty, rate = _check_formula(formula)
            if (qty != Decimal(str(row.get("quantity") or 1)) or rate != Decimal(str(row["unitPrice"]))
                    or unit(formula["unit"]) != unit(row["unit"])):
                raise NeedDetail(f"粘贴的 {i:02d} 与当前报价不一致，请核对最新明细。")
            copied.add(i - 1)
            text = text[:header.start()] + " " + text[formula.end():]

    grouped, ordinary, checks, inherited = set(), set(), [], {}
    for edit in revision.edits:
        if edit.op != "regroup":
            if edit.target and (copied or any(e.op == "regroup" for e in revision.edits)):
                index = row_index(edit.target, rows)
                ordinary.add(index)
                if index in copied:
                    # Reinsert only the row reference for the existing evidence validator.
                    text = edit.target + "，" + text
            checks.append(edit)
            continue
        if (set(edit.model_dump(exclude_defaults=True)) != {"op", "sources", "items"}
                or not edit.sources or not edit.items):
            raise NeedDetail("重组明细需给出原项目和新的计价项目。")
        original_units = set()
        for source in edit.sources:
            i = source_index(source, rows)
            row = rows[i]
            if i in grouped or row.get("pricingRole"):
                raise NeedDetail("仅可重组不同的配件或费用行，门体和联动计价行请单独核对。")
            grouped.add(i)
            original_units.add(row.get("unit"))
            if i in copied:
                continue
            literal = str(source)
            if literal.isdigit():
                search = re.sub(r"(?<![十百千万])[一二两三四五六七八九十](?=项|条|行)", normalize_count, text)
                match = re.search(rf"(?<![\d.a-zA-Z*-])(?:第\s*)?0?{i+1}(?![\d.]|套|元|每|/)(?:项|行|条)?", search)
                if not match:
                    raise NeedDetail("请核对要重组的原明细行号或品名。")
                literal = match[0]
            checks.append(Edit(op="remove", target=literal))
        for item in edit.items:
            if not item.label and len(edit.items) != 1:
                raise NeedDetail("拆分后的每一项需要品名和单价。")
            # An omitted combined name is constructed only from verified live row names.
            from_rows = set()
            if not item.label:
                from_rows.add("label")
            if original_units == {item.unit}:
                from_rows.add("unit")
            inherited[len(checks)] = from_rows
            checks.append(Edit(op="add", **item.model_dump()))
    if grouped & ordinary or copied - (ordinary | grouped):
        raise NeedDetail("有原明细未处理或被重复调整，请核对需要保留的项目。")

    formulas = list(_FORMULA.finditer(text))
    eligible = [e for e in checks if e.op in {"add","set"} and e.price is not None]
    for match in reversed(formulas):
        qty, rate = _check_formula(match)
        candidate = next((e for e in eligible if Decimal(str(e.price)) == rate
                          and Decimal(str(e.quantity or 1)) == qty and unit(e.unit) == unit(match["unit"])), None)
        if not candidate:
            raise NeedDetail("新明细的数量、单价或单位与原话不符，请核对。")
        eligible.remove(candidate)
        count = str(qty) if candidate.quantity is not None else ""
        text = text[:match.start()] + f" {count} {match['unit']}，{rate}元 " + text[match.end():]
    check(replace(revision, text=text, edits=checks), rows, inherited=inherited)


def resolve_edits(revision, rows):
    """Validate the original numbers first. A follow-up may only select a compatible row."""
    if revision.semantic and (any(e.op == "regroup" for e in revision.edits) or "=" in revision.text or "＝" in revision.text):
        _verified_input(revision, rows)
    else:
        check(revision, rows)
    edits = []
    for edit in revision.edits:
        if edit.row is not None:
            index = edit.row - 1
            try:
                literal = row_index(edit.target, rows)
            except UnknownItem:
                # A contextual reference may not override a literal row, a conflicting name or ambiguity.
                if (re.match(r"第?\d", compact(edit.target))
                        or any(compact(r["productName"]) in compact(edit.target) for r in rows)):
                    raise
                if (index >= len(rows) or index >= len(revision.visible_rows)
                        or revision.visible_rows[index] != display_name(rows[index])):
                    raise NeedDetail("没有核对到该报价版本的对应行，请按当前明细定位。")
            else:
                if index != literal:
                    raise NeedDetail("描述的项目与行号不符。")
            edit = edit.model_copy(update={"target":f"第{edit.row}项", "row":None})
        edits.append(edit)
    if any(e.op not in {"set", "remove"} for e in edits):
        return edits
    known, missing = {}, []
    for index, edit in enumerate(edits):
        try:
            i = row_index(edit.target, rows)
            if edit.unit and unit(edit.unit) != unit(rows[i]["unit"]):
                raise NeedDetail(f"{i+1:02d} 的单位是{rows[i]['unit']}，不是{edit.unit}。")
            known[index] = i
        except NeedDetail as exc:
            missing.append((index, str(exc)))
    if not missing:
        return edits
    if len(missing) > 1:
        raise NeedDetail("\n".join(reason for _, reason in missing))
    index, reason = missing[0]
    edit = edits[index]
    choices = {i+1: r for i, r in enumerate(rows) if i not in known.values()
               and (not edit.unit or unit(r["unit"]) == unit(edit.unit))
               and not (r.get("pricingRole") == "mainDoor" and (edit.op == "remove" or edit.quantity is not None))}
    if not re.match(rf"(?:{ROW}|\d{{2}})", compact(edit.target)):
        name = compact(edit.target).removesuffix("的").replace("包套", "门套")
        choices = {n: r for n, r in choices.items() if name in compact(r["productName"]).replace("包套", "门套")}
    if not choices:
        raise NeedDetail(reason + "请核对项目和单位。")
    if revision.answer in choices:
        fixed = edits.copy()
        fixed[index] = edit.model_copy(update={"target": f"第{revision.answer}项"})
        return fixed

    def action(e):
        if e.op == "remove":
            return "去掉"
        suffix = f"/{e.unit}" if e.unit else ""
        fields = []
        if e.price is not None:
            fields.append(f"单价改为 {e.price:.12g} 元{suffix}")
        if e.quantity is not None:
            fields.append(f"数量改为 {e.quantity:.12g}{e.unit}")
        return "，".join(fields)

    lines = []
    for j, i in known.items():
        label = f"{i+1:02d} {rows[i]['productName']}"
        lines.append(f"记下了：去掉 {label}。" if edits[j].op == "remove" else f"记下了：{label} {action(edits[j])}。")
    if revision.answer is not None:
        reason = f"{revision.answer:02d} 不是可选项。" if revision.answer else "还不能确定是哪一项。"
    if edit.op == "remove":
        lines.append(reason + "要去掉哪一项？")
    elif edit.price is not None and edit.quantity is None:
        suffix = f"/{edit.unit}" if edit.unit else ""
        lines.append(reason + f"哪一项改为 {edit.price:.12g} 元{suffix}？")
    else:
        lines.append(reason + f"哪一项要把{action(edit)}？")
    lines.extend(f"{n:02d} {r['productName']}（原价 {r['unitPrice']:.12g} 元/{r['unit']}）"
                 for n, r in list(choices.items())[:10])
    lines.append("回复行号或品名，我再一起试算。原报价未改动。" if known else "回复行号或品名即可试算。原报价未改动。")
    raise NeedRow("\n".join(lines), {n: r["productName"] for n, r in choices.items()})


def display_name(row):
    return "门体" if row.get("pricingRole") == "mainDoor" else row["productName"][:48]


def apply_changes(quote, edits):
    """Resolve indexes against the original preview. A rejected edit discards the entire copy."""
    group, = quote["doorGroups"]
    rows = group["items"]
    door, = [r for r in rows if r.get("pricingRole") == "mainDoor"]
    pending = []
    replacements = {}
    removed, touched = set(), set()
    basis = ""
    for e in edits:
        if e.op in ("outerArea", "framePlusTrim"):
            if basis or any(c.op in {"size", "area"} or c.target for c in edits):
                raise NeedDetail("请先单独切换计价方式，核对新的行号后再改其他明细。")
            basis = group["pricingMode"] = e.op
            group["trimUnitPrice"] = e.price or 0
        elif e.op == "size":
            door.update(width=e.width, height=e.height, quantity=2 if e.width * e.height < 2000000 else None)
        elif e.op == "area":
            door["quantity"] = e.quantity
        elif e.op == "doors":
            if not e.quantity.is_integer():
                raise NeedDetail("订购樘数必须是正整数。")
            group["doorQuantity"] = int(e.quantity)
        elif e.op == "notice":
            quote["noticeText"] = e.label
        elif e.op == "regroup":
            indices = [source_index(source, rows) for source in e.sources]
            removed.update(indices)
            combined = "+".join(rows[i]["productName"] for i in indices)
            replacements[min(indices)] = [
                dict(productName=item.label or combined, quantity=item.quantity or 1, unit=unit(item.unit),
                     unitPrice=item.price, pricingRole="", category="配件") for item in e.items]
        elif e.op == "add":
            if any(compact(e.label) == compact(row["productName"]) for row in rows + pending):
                raise NeedDetail(f"已有“{e.label}”，请改数量或单价，避免重复收费。")
            pending.append(dict(productName=e.label, quantity=e.quantity or 1, unit=unit(e.unit or "项"),
                                unitPrice=e.price, pricingRole="", category="配件"))
        else:
            i = row_index(e.target, rows)
            row = rows[i]
            if i in removed or (e.op == "remove" and i in touched):
                raise NeedDetail("同一行不能同时修改和删除。")
            touched.add(i)
            if e.op == "remove":
                if row is door:
                    raise NeedDetail("门体是主计价行，不能删除。")
                removed.add(i)
            elif e.op == "rename":
                row.update(productName=e.label, accessoryId=None)
            else:
                if e.unit and unit(e.unit) != unit(row["unit"]):
                    raise NeedDetail(f"第{i+1}项的单位是{row['unit']}，请核对。")
                if e.quantity is not None:
                    if row is door:
                        raise NeedDetail("请说明是要改“订购樘数”还是“门体计价面积”。")
                    row["quantity"] = e.quantity
                if e.price is not None:
                    if row is door and e.price <= 0:
                        raise NeedDetail("门体单价必须大于零。")
                    row["unitPrice"] = e.price
    retained = [r for i, r in enumerate(rows) if i not in removed] + pending
    names = {compact(r["productName"]) for r in retained}
    for index, items in sorted(replacements.items(), reverse=True):
        for row in items:
            name = compact(row["productName"])
            if not name or name in names or len(name) > 180 or name.startswith(("=", "+", "@")):
                raise NeedDetail("重组后的品名重复、过长或无效，请核对。")
            names.add(name)
        position = sum(i not in removed for i in range(index))
        retained[position:position] = items
    group["items"] = retained
    return basis
