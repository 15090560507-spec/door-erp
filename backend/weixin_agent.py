"""Typed, unprivileged tools for the Weixin intake model. No free-form ERP commands."""
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError

import weixin_orders
import weixin_tasks
import weixin_quote
import weixin_quote_edit
import weixin_design


PROMPT = """
微信文字业务助手：先理解整句和 context，再决定是否调用一个 ERP 工具。仍返回一个 JSON 对象。
开新单、普通填表与补充资料按原 fields 规则。业务请求返回 {"fields":{},"questions":[],"tool":{"name":"...","target":{}}}。
工具与参数只放在 tool 内，不要生成可执行指令、价格结果、订单编号或回复正文。
target 省略表示当前单。可组合 customer（本轮原文中的客户称呼，不扩写地名）、door（门型）、
day（今天/昨天/前天，指草稿更新日）或单独 previous:true（刚才切走的上一单）。
只填用户本轮指明的条件。“那个单门”用 door，不把“那个”当客户名。context.recent 仅是操作记录，不能抄作本轮指令。
即使客户不是当前客户也应按本轮指定对象调用工具，由系统查找，不能把指代客户写入 fields。
客户可能仅存在 ERP 绘图任务中。查询这类订单也使用 open、lookup、sheet、effect、price 等工具并给出 target。
例如“给台州林虹报个价”用 {"name":"price","target":{"customer":"台州林虹"}}，即使没说单价也要保留客户名。
例如“台州林虹那张门有多高”用 {"fields":{},"questions":[],"lookup":["dh"],"tool":{"name":"lookup","target":{"customer":"台州林虹"}}}。
可用 name：
orders 列最近订单；open 查看/切换草稿；lookup 查参数（另在顶层 lookup 给字段数组）；
compare 比较两单，target 和 other 为两个对象，省略二者指当前和上一单；
quote_count 统计本人微信保存的报价份数，target.day 指统计日，省略默认今天；
quote_info 问以前报多少钱、单价或合计；quote_image 取已保存的报价图片；price 重新按每平单价试算，
单价用 unitPrice 数字，只能抄本轮明示的每平价格，没说就省略，不能把尺寸当单价；
紧接价格查询或报价的“那按1200呢”是当前单 price，unitPrice 为 1200。单独数字不要推测为报价。
quote_items 只计列明的门体和配件，可首次报价或重报。“其余不报”只排除其它费用，不是取消整单。
只输出 target 和 itemNames，按原文摘录每套配件的完整名称，组合价只列一项，不输出数字或计算结果。
例如“上一单门体每平1500，拉手和指纹锁合计2000一套，其他不需要报价”用
{"name":"quote_items","target":{"previous":true},"itemNames":["拉手和指纹锁"]}。不同单价分别列名。不能省略配件或编造名称。
quote_edit 修改当前或指定订单的报价明细，绝不能用 price 代替配件单价，也不改生产参数。
context.quote.rows 是当前报价的 [行号,品名,单位,指定数量,单价]，只能帮助理解，所有修改值必须来自本轮文字。
tool.edits 是修改列表。target 原样摘录本轮项目简称或“第2项”，不要替用户猜行号；每项仅填对应字段。
例如“合页算两套，每套120元，另加安装费300元”，
则 {"name":"quote_edit","edits":[{"op":"set","target":"合页","price":120,"quantity":2},{"op":"add","label":"安装费","price":300}]}。
set 可只改 price 或 quantity；add 可加 unit 和 quantity；remove 只给 target，删除报价行，不删除订单；
doors 用 quantity 改订购樘数；size 用 width 和 height 改计价毫米尺寸；area 用 quantity 改门体计价面积；
framePlusTrim 用 price 写门套每平单价，门框和门套分算；outerArea 切回外围面积；
rename 用 target 和 label 改明细品名；notice 用 label 替换报价备注。不要补默认值、计算金额或写部分修改，信息不足 edits 传 []。
sheet 黑白线稿，effect 单张效果图，front/back/both 带正面/背面/双面效果图的订单，view 取效果图或查进度；
要求按用户另发的图片配色时，在 effect/front/back/both 工具中另加 "colorSample":true，等待一张色板。
需要参考本人图片的款式、部件或整体风格时，在 effect/front/back 工具中加 referenceParts 数组，按图片顺序，
每张填 自动匹配、门扇、门框、门套、圆盘、花枝、线条、拉手、玻璃、纹理、色板 之一，不明用途填自动匹配。
刚发一张图后说“就照这个样子做”是 {"name":"effect","referenceParts":["自动匹配"]}。参考图不是客户名。
context.render.attached 表示本轮附图数量。渲染参考图不得当作订单资料录入，只有明确要求按颜色配色时才用 colorSample。
“做张订单效果图，颜色照我后面发的样品”是 front 加 colorSample:true。只给色号或文字颜色不算色板。
context.render 是当前单尚待确认的渲染要求或暂存的色板，并非生产色号。此时只补充调深、调浅的要求，
用 darken 或 lighten，例如“这回门板的明度往下压一点”是 darken。只限当前单，不填 fields，不修改生产参数。
resize 相对修改门框高度或宽度，axis 用 dh 或 dw，delta 为有符号整数毫米，只填本轮明确的增减量；
clarify 无法确定指代、多个不相容的操作、越权或没有对应工具时请用户核对。
例如“张老板那个门按1500重新算一下” → {"name":"price","target":{"customer":"张老板"},"unitPrice":1500}；
“刚才那个单门多少钱来着” → {"name":"quote_info","target":{"door":"单门"}}；
“不对，我说的是昨天那个” → {"name":"open","target":{"day":"昨天"}}；
“其他不变，高度增加100” → {"name":"resize","axis":"dh","delta":100}，不可把 100 当最终高度；
“张老板和李老板的单子有什么区别” → {"name":"compare","target":{"customer":"张老板"},"other":{"customer":"李老板"}}。
同一请求可先定位再执行，不要同时改参数和报价/出图。工具调用时不填 fields、drawing、orderIntent。
不能调用确认、保存、删除、付款工具，不能将否定、引用、假设、询问用法理解为操作。
"""


class Reference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    customer: str = Field(default="", max_length=120)
    door: str = Field(default="", max_length=12)
    day: Literal["今天", "昨天", "前天", ""] = ""
    previous: bool = False


class Tool(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: Literal["orders", "open", "lookup", "compare", "quote_count", "quote_info", "quote_image",
                  "price", "quote_edit", "quote_items", "sheet", "effect", "front", "back", "both", "view", "resize", "darken", "lighten", "clarify"]
    target: Reference = Field(default_factory=Reference)
    other: Reference | None = None
    unitPrice: float | None = Field(default=None, gt=0, le=9999999.99, allow_inf_nan=False)
    axis: Literal["dw", "dh"] | None = None
    delta: int | None = Field(default=None, ge=-99999, le=99999)
    colorSample: bool = False
    edits: list[weixin_quote.Edit] = Field(default_factory=list, max_length=12)
    itemNames: list[str] = Field(default_factory=list, max_length=12)
    referenceParts: list[str] = Field(default_factory=list, max_length=8)


class Plan(NamedTuple):
    row: sqlite3.Row | None = None
    reply: str = ""
    drawing: str = ""
    quote: str | float | weixin_quote.Revision | weixin_quote.SpecifiedQuote | None = None
    view: bool = False
    change: dict | None = None
    design: weixin_design.Design | None = None


UNCLEAR = "还没确定是哪一单、要做什么，本次没有改动。请说客户和具体要求，或发“最近订单”核对。"
DRAWINGS = {"sheet", "effect", "front", "back", "both", "view"}
CHINA = timezone(timedelta(hours=8))
NEGATION = re.compile(r"不要|别|不用|取消|暂不|假如|如果|无需|不想|不需要|不再|不许|不生成|不出|不改")


def date_for(day):
    return datetime.now(CHINA).date() - timedelta(days={"今天": 0, "昨天": 1, "前天": 2}[day])


def fields(row):
    return {f["key"]: f["value"] for f in json.loads(row["content"])["fields"]}


def recent(con, uid, generation):
    # Only send the model action metadata; never enumerate customers, keys or other drafts' transcripts.
    rows = con.execute("SELECT d.active, f.action FROM focus f JOIN drafts d ON d.id=f.draft_id "
                       "WHERE d.uid=? AND d.generation=? ORDER BY f.rowid DESC LIMIT 2", (uid, generation))
    return [{"current": bool(row["active"]), "action": row["action"]} for row in rows]


def resolve(rows, ref, text, *, shared=None):
    customer = ref.customer.strip()
    if (customer and customer not in text) or ref.door not in text or ref.day not in text:
        return None, UNCLEAR
    if ref.previous:
        if customer or ref.door or ref.day or not re.search(r"上[一个份张次笔单]|刚才|刚刚|之前|前面|两|俩|对比|比较", text):
            return None, UNCLEAR
        row = next((r for r in rows if not r["active"] and r["visited"]), None)
        return (row, "") if row else (None, "还没有上一份操作过的订单，请先发“最近订单”选择。")
    if not (customer or ref.door or ref.day):
        row = next((r for r in rows if r["active"]), None)
        return (row, "") if row else (None, "没有当前订单，请发客户和门的要求，或发“最近订单”。")
    day = date_for(ref.day) if ref.day else None
    matches = []
    for row in rows:
        values = fields(row)
        name = values.get("dhdw", "")
        if customer and name != customer and not (len(customer) >= 2 and name.endswith(customer)):
            continue
        if ref.door and values.get("door_type") != ref.door:
            continue
        if day and datetime.fromtimestamp(row["updated"], CHINA).date() != day:
            continue
        matches.append(row)
    if shared and customer and not day:
        matches, error = weixin_orders.match_drawings(*shared, customer, matches, door=ref.door)
        if error:
            return None, error
        if not matches:
            return None, f"在你的微信订单和 ERP 绘图任务中未找到“{customer}”。请核对客户名或发送 ERP 任务编号。"
    if not matches:
        return None, "近 30 天本次绑定未找到匹配的订单，未切换。请发“最近订单”核对。"
    if len(matches) > 1:
        return None, "\n".join(["有多份订单符合条件，未切换，请发“切换到 #编号”：",
                                *(weixin_orders.label(r) for r in matches[:weixin_orders.PAGE_SIZE])])
    return matches[0], ""


def compare(left, right, labels):
    def show(value):
        return ("是" if value else "否") if isinstance(value, bool) else str(value)

    a, b = fields(left), fields(right)
    lines = ["① " + weixin_orders.label(left), "② " + weixin_orders.label(right)]
    for key, label in labels.items():
        if key != "dhdw" and a.get(key) != b.get(key):
            lines.append(f"{label}：① {show(a.get(key, '未填'))} / ② {show(b.get(key, '未填'))}")
    if len(lines) == 2:
        lines.append("除客户名称外，已录入的参数一致。")
    return "\n".join(lines)


def resize(tool, text, row, labels):
    # The model picks the axis; the original value, sign and amount must all be independently verified.
    axis, delta = tool.axis, tool.delta
    old = fields(row).get(axis)
    dim = "高" if axis == "dh" else "宽"
    sign = r"增加?|加[高宽]?|提高|增高|增大|调高|拉高|扩大|多|\+" if delta and delta > 0 else r"减少?|降低|降|调低|缩小|缩短|矮|少|-"
    if (not axis or not delta or not isinstance(old, int) or not 0 < old + delta < 1000000
            or dim not in text or ("宽" if axis == "dh" else "高") in text
            or re.findall(r"\d+(?:\.\d+)?", text) != [str(abs(delta))]
            or not re.search(rf"(?:{sign})\s*{abs(delta)}", text)
            or NEGATION.search(text) or len(text) > 200
            or re.search(r"见光|门扇|门洞|门板|包套|门套|锁|拉手|气窗|厘米|公分|[0-9]\s*(?:米|cm|m(?!m))|"
                         r"不[增减加]|是否|能否|吗|[?？]|报价|单价|出图|线稿|效果图|渲染", text, re.I)):
        return Plan(reply="未修改尺寸。请核对原门框宽高，并明确要增加或减少多少毫米。")
    return Plan(row, change={"key": axis, "label": labels[axis], "quote": text[:200], "value": old + delta})


def plan(con, uid, generation, text, result, labels, *, unresolved=False):
    """Resolve one tool call without modifying any ERP order."""
    try:
        tool = Tool.model_validate(result["tool"])
    except ValidationError:
        return Plan(reply=UNCLEAR)
    name, target = tool.name, tool.target
    if (name == "clarify" or result["fields"] or result["questions"] or result.get("drawing")
            or (tool.colorSample and name not in {"effect", "front", "back", "both"})
            or (tool.referenceParts and (tool.colorSample or name not in {"effect", "front", "back"}))
            or (tool.edits and name != "quote_edit")
            or (tool.itemNames and name != "quote_items")
            or result.get("orderIntent") in ("new", "clarify")
            or (tool.other and name != "compare") or (tool.unitPrice is not None and name != "price")
            or ((tool.axis or tool.delta is not None) and name != "resize")):
        return Plan(reply=UNCLEAR)
    if name == "orders":
        return Plan(reply=weixin_orders.select(con, uid, generation, "最近订单").reply)
    if name == "quote_count":
        if (target.customer or target.door or target.previous or target.day not in text
                or any(d in text and d != (target.day or "今天") for d in ("今天", "昨天", "前天"))
                or re.search("本周|这周|本月|这个月|历史|上周|上月|最近", text)):
            return Plan(reply="可按今天、昨天或前天统计本次微信绑定的已保存报价。")
        day = target.day or "今天"
        count = con.execute("SELECT count(*) FROM quote_log q JOIN drafts d ON q.draft_id=d.id "
                            "WHERE d.uid=? AND d.generation=? AND date(q.saved_at,'+8 hours')=?",
                            (uid, generation, date_for(day).isoformat())).fetchone()[0]
        return Plan(reply=f"{day}本次微信绑定已记录 {count} 份确认保存的报价，不含试算或网页报价。")

    if unresolved and not (target.customer.strip() or target.door or target.day or target.previous):
        return Plan(reply="没有匹配到指定订单，请发“最近订单”核对客户和门型。")
    rows = con.execute("SELECT d.*, f.rowid AS visited, f.action FROM drafts d LEFT JOIN focus f ON f.draft_id=d.id "
                       "WHERE d.uid=? AND d.generation=? ORDER BY f.rowid DESC, d.updated DESC",
                       (uid, generation)).fetchall()
    # Do not silently act on the current draft if a customer named in the request was omitted.
    refs = (target, tool.other)
    if any(day in text and not any(ref and ref.day == day for ref in refs) for day in ("昨天", "前天")):
        return Plan(reply=UNCLEAR)
    if re.search(r"老板|先生|女士|师傅", text) and not any(ref and ref.customer for ref in refs):
        return Plan(reply=UNCLEAR)
    names = {fields(r).get("dhdw") for r in rows}
    for customer in names:
        if customer and customer in text and not any(
                ref and ref.customer and customer.endswith(ref.customer) for ref in refs):
            return Plan(reply=UNCLEAR)
    rows = weixin_tasks.unique(rows)
    shared = name in {"open", "lookup", "sheet", "front", "back", "both", "effect",
                      "price", "quote_items", "quote_info", "quote_image"}
    row, error = resolve(rows, target, text, shared=(con, uid, generation) if shared else None)
    if error:
        return Plan(reply=error)
    if name == "compare":
        other, error = resolve(rows, tool.other or Reference(previous=True), text)
        if error or other["id"] == row["id"]:
            return Plan(reply=error or "这两个条件指向同一单，请指定另一位客户或门型。")
        return Plan(reply=compare(row, other, labels))
    if name == "open":
        return Plan(row, view=True)
    if name == "lookup":
        return Plan(row) if result.get("lookup") else Plan(reply=UNCLEAR)
    if name == "resize":
        return resize(tool, text, row, labels)
    if name == "quote_edit":
        return Plan(row, quote=weixin_quote.Revision(text, tool.edits))
    if name == "quote_items":
        # Strip only verified references, keeping every number and negation for validation.
        value = text
        for token in (target.customer, target.door, target.day):
            if token:
                value = value.replace(token, "", 1)
        if target.previous:
            value = re.sub(r"上(?:一)?(?:个客户|张订单|份订单|单)|刚才那单", "", value, count=1)
        value = re.sub(r"^(?:请|麻烦)?(?:帮我)?(?:给|为|把)?(?:刚才|之前)?(?:那|这)?(?:个|张|份)?(?:订单|单子|单)?的?[,，:： ]*", "", value)
        action = weixin_quote_edit.specified_quote(value, names=tool.itemNames)
        return Plan(row, quote=action or weixin_quote.SpecifiedQuote(question=weixin_quote_edit.ITEM_QUESTION))
    if NEGATION.search(text):
        return Plan(reply=UNCLEAR)
    if tool.referenceParts:
        if (not re.search(r"图|照|参考|款式|造型|样子|风格|就用这|素材", text)
                or any(part not in weixin_design.PARTS for part in tool.referenceParts)):
            return Plan(reply="请说明要参考图片的哪个部分，例如门扇款式、门框或纹理。")
        return Plan(row, design=weixin_design.Design(tool.referenceParts, name, text[:500]))
    if name in {"darken", "lighten"}:
        darker = bool(re.search(r"加深|压暗|[调偏更再稍点些]深|[深暗](?:一?[点些]|一度)|(?:明度|亮度).{0,5}[降低下压]", text))
        lighter = bool(re.search(r"提亮|[调偏更再稍点些]浅|[浅亮](?:一?[点些]|一度)|(?:明度|亮度).{0,5}[升高上提]", text))
        if (not row["active"] or darker == lighter or darker != (name == "darken")
                or re.search(r"色号|生产|报价|改订单|确认|[?？]|\d", text)):
            return Plan(reply=UNCLEAR)
        return Plan(row, drawing="dark" if darker else "light")
    if name in DRAWINGS:
        if name == "sheet" and (not re.search("画|绘|稿|图|单子|订单|订货单", text)
                                or re.search("改成|换成|调整|修改|增加|减少|确认|报价", text)):
            return Plan(reply=UNCLEAR)
        if name in {"sheet", "effect"} and re.search(r"线稿|订货单|订单", text) and re.search("效果图|渲染图", text):
            return Plan(reply=UNCLEAR)
        return Plan(row, drawing=name)
    if name in {"quote_info", "quote_image"}:
        return Plan(row, quote="info" if name == "quote_info" else "view")
    price = weixin_quote.intent(text)
    if price in {"cancel", "custom", "confirm"} or not tool.unitPrice:
        return Plan(row, quote="custom" if price == "custom" else "ask")
    # Colloquial "按1500重新算" still needs one unambiguous price from this turn, never a guessed dimension.
    if price != tool.unitPrice:
        follow_up = (row["active"] and "action" in row.keys() and row["action"] in {"price", "quote_info", "quote_image"}
                     and re.fullmatch(r"(?:那|改成|换成)?按\s*\d+(?:\.\d+)?(?:元)?(?:呢|吧)?[?？。]?", text))
        if not follow_up and not re.search(r"按\s*[¥￥]?\d+(?:\.\d+)?(?:元)?\s*(?:重新|再)?(?:算|报|计价)", text):
            return Plan(row, quote="ask")
        price = weixin_quote.intent(re.sub(r"按\s*(?=[¥￥]?\d)", "单价", text))
    return Plan(row, quote=price if price == tool.unitPrice else "ask")
