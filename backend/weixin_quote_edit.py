"""Bounded edits to one quotation snapshot, never to the production order."""
import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    op: Literal["set", "add", "remove", "doors", "size", "area", "framePlusTrim", "outerArea", "rename", "notice"]
    target: str = Field(default="", max_length=80)
    price: float | None = Field(default=None, ge=0, le=9999999.99)
    quantity: float | None = Field(default=None, gt=0, le=99999)
    width: int | None = Field(default=None, gt=0, le=99999)
    height: int | None = Field(default=None, gt=0, le=99999)
    unit: str = Field(default="", max_length=4)
    label: str = Field(default="", max_length=180)


@dataclass(eq=False)
class Revision:
    text: str
    edits: list[Edit]


class NeedDetail(ValueError):
    pass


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
UNIT = r"套|个|只|对|把|副|件|项|米|樘|扇|支|根|次|组|块|平米|平方米|平方|平|m2"
BAD = re.compile(r"不改|不用改|不要改|别改|不要删|别删|不删除|不加|别加|如果|假如|暂不|取消|确认|怎么|如何|是否|[?？]|负|[-−~%]|万|千元")


def compact(text):
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).lower()).strip("。,!;.")
    # Normalize simple spoken row numbers and quantities, not names or guessed money amounts.
    return re.sub(r"(?<![十百千万])([一二两三四五六七八九十])(?=项|条|行|樘|套|把|个|对|副|支|件|组|块)",
                  lambda m: str("一二三四五六七八九十".index(m[1].replace("两", "二")) + 1), text)


def likely(text, has_quote):
    s = compact(text)
    if re.search(r"新单|查看报价单|确认报价|取消报价|不报价|不要报价|效果图|线稿", s):
        return False
    if re.search(rf"单樘明细|报价明细|{ROW}|计价(?:宽|高|面积|尺寸)|(?:门套|包套).{{0,8}}(?:单价|另算|分开)|门框面积|按外围面积", s):
        return True
    if has_quote and re.search(r"^(?:把|将)?\d{2}(?:单价|数量|改|删)|^(?:去掉|删除|删掉)\d{2}$", s):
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
    s = compact(text)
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
    result = []
    for clause in re.split(r"[,;、]", s):
        clause = re.sub(r"^(?:再|然后)?(?:把|将)?", "", clause)
        same_rate = re.fullmatch(rf"(?:单价|每({UNIT})){CHANGE}({NUM})(?:元|块)?", clause)
        if same_rate and result and result[-1].op == "set" and result[-1].price is None:
            result[-1] = Edit.model_validate({**result[-1].model_dump(), "price": float(same_rate[2]),
                                               "unit": same_rate[1] or result[-1].unit})
            continue
        size = re.fullmatch(rf"计价尺寸{CHANGE}(\d+)[x×*](\d+)(?:mm|毫米)?", clause)
        area = re.fullmatch(rf"(?:门体)?计价面积{CHANGE}({NUM})(?:平米|平方|平方米|m2|平)?", clause)
        doors = re.fullmatch(rf"(?:订购数量|樘数|报价数量){CHANGE}(\d+)樘?", clause)
        remove = re.fullmatch(r"(?:去掉|删除|删掉|移除|减掉)(.+)|(.+?)(?:去掉|删除|删掉|移除|不计价|不算了)", clause)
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
            if re.search("另算|分开|另计|备注|说明|须知|名称|计价|尺寸|面积", rate[1]):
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
    return "m2" if compact(value) in ("平", "平方", "平米", "平方米", "m2") else value


def check(revision):
    s = compact(revision.text)
    if not revision.edits or len(revision.edits) > 12 or BAD.search(s) or len(s)>600:
        raise NeedDetail("请说明要改哪一项和改后的值。")
    # A row number, a unit suffix or an inferred total is not a new price.
    evidence_text = s
    for change in revision.edits:
        for label in (change.target, change.label):
            if label and re.search(r"\d", compact(label)):
                evidence_text = evidence_text.replace(compact(label), "", 1)
    numbers = [float(n) for n in re.findall(NUM, evidence_text.replace("m2", ""))]
    for change in revision.edits:
        op = change.op
        allowed = {"add": {"price", "label", "quantity", "unit"}, "set": {"target", "price", "quantity", "unit"},
                   "remove": {"target"}, "doors": {"quantity"}, "area": {"quantity"},
                   "size": {"width", "height"}, "framePlusTrim": {"price"}, "outerArea": set(),
                   "rename": {"target", "label"}, "notice": {"label"}}[op]
        args = {k for k, v in change.model_dump().items() if k != "op" and v is not None and v != ""}
        required = allowed - ({"quantity", "unit"} if op == "add" else {"price", "quantity", "unit"} if op == "set" else set())
        if (not required <= args <= allowed or (op == "set" and not args.intersection({"price", "quantity"}))
                or compact(change.label) not in s or compact(change.target) not in s
                or (change.unit and (not re.fullmatch(UNIT, change.unit) or
                    (change.unit != "项" and compact(change.unit) not in s and unit(change.unit) != "m2")))
                or any(c in change.label for c in "\r\n") or change.label.lstrip().startswith(("=", "+", "@"))
                or (change.label and not change.label.strip())):
            raise NeedDetail("请用明细里的名称或行号指定项目，并写清要改的数值。")
        for v in (change.price, change.quantity, change.width, change.height):
            if v is not None:
                if v not in numbers:
                    raise NeedDetail("没有核对到对应的原文数值。")
                numbers.remove(v)
        if change.price is not None and round(change.price, 2) != change.price:
            raise NeedDetail("单价最多保留两位小数。")
        if change.quantity is not None and round(change.quantity, 4) != change.quantity:
            raise NeedDetail("数量或面积最多保留四位小数。")
        if (change.price is not None and re.search(r"降价|涨价|优惠|减价|多收|少收|便宜|打折|加价|下调|上调", s)
                and not re.search(r"调到|调至|改成|改为|调整为", s)):
            raise NeedDetail("请写明调整后的单价，不能把差额当单价。")
        evidence = {"add": "新增|加|补|另收", "remove": "删|去掉|移除|减掉|不要|不算|不计|拿掉",
                    "doors": "樘|订购数量", "area": "面积|平方|平米|m2", "size": "尺寸|宽|高",
                    "framePlusTrim": "门框面积|分开|分算|另算|另计", "outerArea": "外围",
                    "rename": "改|换|名称", "notice": "备注|说明|须知", "set": "单价|数量|改|调整|按|算|元|价格|收|每"}
        if not re.search(evidence[op], s):
            raise NeedDetail("没有核对到这项修改要求。")
    if numbers:
        raise NeedDetail("有数字没有对应到明细，请分开说明。")


def row_index(target, rows):
    key = compact(target).removesuffix("的")
    if re.fullmatch(ROW + r"|\d{2}", key):
        n = int(re.search(r"\d+", key)[0])
        if 1 <= n <= len(rows):
            return n-1
    elif key:
        def matches(row):
            if key in ("门体", "门", "门价", "主门", "门板"):
                return row["pricingRole"] == "mainDoor"
            return key.replace("包套", "门套") in compact(row["productName"]).replace("包套", "门套")
        found = [i for i, r in enumerate(rows) if matches(r)]
        if len(found) == 1:
            return found[0]
        if found:
            raise NeedDetail("“" + target + "”匹配多项：" + "、".join(f"第{i+1}项" for i in found) + "。请指定行号。")
    raise NeedDetail(f"没有找到“{target}”。请核对行号，新增项目请说名称和单价。")


def apply_changes(quote, edits):
    """Resolve indexes against the original preview. A rejected edit discards the entire copy."""
    group, = quote["doorGroups"]
    rows = group["items"]
    door, = [r for r in rows if r.get("pricingRole") == "mainDoor"]
    pending = []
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
    group["items"] = [r for i, r in enumerate(rows) if i not in removed] + pending
    return basis
