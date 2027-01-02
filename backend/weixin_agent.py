"""Typed, unprivileged tools for the Weixin intake model. No free-form ERP commands."""
import json
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError

import weixin_orders
import weixin_tasks
import weixin_work as work
import weixin_quote
import weixin_quote_edit
import weixin_design
import weixin_workspace as workspace


PROMPT = """
微信文字业务助手：先理解整句和 context，再决定是否调用一个 ERP 工具。仍返回一个 JSON 对象。
开新单、普通填表与补充资料按原 fields 规则。业务请求返回 {"fields":{},"questions":[],"tool":{"name":"...","target":{}}}。
工具与参数只放在 tool 内，不要生成可执行指令、价格结果、订单编号或回复正文。
target 省略表示当前单。可组合 customer（本轮原文中的客户称呼，不扩写地名）、door（门型）、
day（今天/昨天/前天，指 ERP 建单日或私人草稿更新日）或单独 previous:true（刚才切走的上一单）。
只填用户本轮指明的条件。“那个单门”用 door，不把“那个”当客户名。context.recent 仅是操作记录，不能抄作本轮指令。
即使客户不是当前客户也应按本轮指定对象调用工具，由系统查找，不能把指代客户写入 fields。
客户可能仅存在 ERP 绘图任务中。查询这类订单也使用 open、lookup、sheet、effect、price 等工具并给出 target。
例如“给台州林虹报个价”用 {"name":"price","target":{"customer":"台州林虹"}}，即使没说单价也要保留客户名。
例如“台州林虹那张门有多高”用 {"fields":{},"questions":[],"lookup":["dh"],"tool":{"name":"lookup","target":{"customer":"台州林虹"}}}。
业务咨询、讨论方案、解释术语和闲聊直接用 {"fields":{},"questions":[],"tool":{"name":"chat","answer":"简短自然的中文答复"}}。
咨询不必要求用户先填表。建议与已确定的订单事实要区分，不猜测用户之前说过的话。
chat 无权执行操作、查其他单、提供订单金额或宣称操作成功。涉及实际订单和报价查询时使用对应工具，不得用 chat 编造结果。
客户切换优先于填表。当前正在录甲也可以直接处理乙，不要让用户重复甲的资料。点名的客户必须填入 target。
例如“甲先放一下，算算乙那单每平1500”用 {"name":"price","target":{"customer":"乙"},"unitPrice":1500}。
非 agent 模式才使用 quote_and_render：target 是报价对象、other 是效果图对象，按语义区分，不按出现顺序。
涉及已有订单的操作以上述工具为准，不把客户切换当开新单或多规格录入；只在真正录入多樘新门时才提问 multiple。
可用 name：
orders 列最近订单；open 查看/切换草稿；lookup 查参数（另在顶层 lookup 给字段数组）；
compare 比较两单，target 和 other 为两个对象，省略二者指当前和上一单；
quote_count 统计本人微信保存的报价份数，target.day 指统计日，省略默认今天；
quote_info 问以前报多少钱、单价或合计；quote_image 取已保存的报价图片；price 重新按每平单价试算，
单价用 unitPrice 数字，只能抄本轮明示的每平价格，没说就省略，不能把尺寸当单价；
在明确等待单价时，数字是当前单的报价回答；其他时候不能把裸数字猜成单价。不要从历史抄单价。
quote_items 只计列明的门体和配件，可首次报价或重报。“其余不报”只排除其它费用，不是取消整单。
只输出 target 和 itemNames，按原文摘录每套配件的完整名称，组合价只列一项，不输出数字或计算结果。
例如“上一单门体每平1500，拉手和指纹锁合计2000一套，其他不需要报价”用
{"name":"quote_items","target":{"previous":true},"itemNames":["拉手和指纹锁"]}。不同单价分别列名。不能省略配件或编造名称。
quote_edit 修改当前或指定订单的报价明细，绝不能用 price 代替配件单价，也不改生产参数。
context.quote.rows 是当前报价的 [行号,品名,单位,指定数量,单价]，只能帮助理解，所有修改值必须来自本轮文字。
tool.edits 是修改列表。target 原样摘录本轮项目简称或“第2项”，不要替用户猜行号；每项仅填对应字段。
同一句中的删除和调价要分开。即便行号超出明细也保留原号，由系统追问，不自行纠错或漏掉另一项。
例如“04拉手去掉 06价格改为1680/套”用 {"name":"quote_edit","edits":[{"op":"remove","target":"04拉手"},{"op":"set","target":"06","price":1680,"unit":"套"}]}。
例如“合页算两套，每套120元，另加安装费300元”，
则 {"name":"quote_edit","edits":[{"op":"set","target":"合页","price":120,"quantity":2},{"op":"add","label":"安装费","price":300}]}。
set 可只改 price 或 quantity；add 可加 unit 和 quantity；remove 只给 target，删除报价行，不删除订单；
doors 用 quantity 改订购樘数；size 用 width 和 height 改计价毫米尺寸；area 用 quantity 改门体计价面积；
framePlusTrim 用 price 写门套每平单价，门框和门套分算；outerArea 切回外围面积；
rename 用 target 和 label 改明细品名；notice 用 label 替换报价备注。不要补默认值、计算金额或写部分修改，信息不足 edits 传 []。
重组配件用 regroup，sources 列出原行号或原品名，items 列出新项目（label、price、unit、quantity）。
合并或拆分后未涉及的项目保持不动，复制的旧明细不是新费用，等号后是小计，不是另一笔单价。
sheet 黑白线稿，effect 单张效果图，front/back/both 带正面/背面/双面效果图的订单，view 取效果图或查进度；
edit 在上一张图上做局部调整，不是从头生成。context.render.previousMode 表示本单上次渲染的版式，
preview 是单图，front/back/both 是正面/背面/双面效果图订单。followingImage 为真表示正在接着讨论上一次出图。
刚出图后，即使没说“图”或客户名，也要结合上次的图理解本轮要求。局部修图用 edit；试搭素材、重新出图用 render。
例如“门扇的线条太粗了 改细一点”“让中间看起来更通透，其他不动”。不限于这些措辞，不必把要求映射到订单参数。
只选工具，系统会将原话用于改图。不能编造改动或代替用户确认。咨询、评价但没要求改动时用 chat。
要求按用户另发的图片配色时，在 effect/front/back/both 工具中另加 "colorSample":true，等待一张色板。
需要参考本人图片的款式、部件或整体风格时，在 effect/front/back 工具中加 referenceParts 数组，按图片顺序，
每张填 自动匹配、门扇、门框、门套、圆盘、花枝、线条、拉手、玻璃、纹理、色板 之一，不明用途填自动匹配。
刚发一张图后说“就照这个样子做”是 {"name":"effect","referenceParts":["自动匹配"]}。参考图不是客户名。
context.render.attached 表示本轮附图数量。渲染参考图不得当作订单资料录入，只有明确要求按颜色配色时才用 colorSample。
“做张订单效果图，颜色照我后面发的样品”是 front 加 colorSample:true。只给色号或文字颜色不算色板。
context.render.mode 是待确认方案，此时可用 darken 或 lighten 修改方案明度；previousMode 是已生成的图。
只有已生成图、没有待确认方案时，所有相对调整都基于已有图，用 {"tool":{"name":"edit"}}。
原话由系统直接交给修图工具，不要将相对变化当成新的色号、款式或订单参数，不要填写额外参数。
resize 相对修改门框高度或宽度，axis 用 dh 或 dw，delta 为有符号整数毫米，只填本轮明确的增减量；
clarify 无法确定指代、多个不相容的操作、越权或没有对应工具时请用户核对。
例如“张老板那个门按1500重新算一下” → {"name":"price","target":{"customer":"张老板"},"unitPrice":1500}；
“刚才那个单门多少钱来着” → {"name":"quote_info","target":{"door":"单门"}}；
“不对，我说的是昨天那个” → {"name":"open","target":{"day":"昨天"}}；
“其他不变，高度增加100” → {"name":"resize","axis":"dh","delta":100}，不可把 100 当最终高度；
“张老板和李老板的单子有什么区别” → {"name":"compare","target":{"customer":"张老板"},"other":{"customer":"李老板"}}。
同一请求可先定位再执行。不要同时写生产参数和报价/出图。工具调用时不填 fields、drawing、orderIntent。
不能调用确认、保存、删除、付款工具，不能将否定、引用、假设、询问用法理解为操作。
"""


class Reference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    customer: str = Field(default="", max_length=120)
    door: str = Field(default="", max_length=12)
    day: Literal["今天", "昨天", "前天", ""] = ""
    result: Literal["sheet", "render", "quote", "estimate", "dxf", "summary", ""] = ""
    previous: bool = False
    pick: int | None = Field(default=None, ge=1, le=workspace.PAGE)


class Output(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ref: str = Field(pattern=r"^v[1-9]\d?$")
    format: Literal["dxf", "estimate", "summary", "sheet"]


class Tool(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: Literal["chat", "quote_and_render", "orders", "tasks", "open", "lookup", "compare", "quote_count", "quote_info", "quote_image", "unfinished", "resume", "review", "dxf", "deliver",
                  "price", "quote_edit", "quote_items", "sheet", "render", "effect", "front", "back", "both", "view", "edit", "resize", "revise", "darken", "lighten", "clarify"]
    target: Reference = Field(default_factory=Reference)
    query: workspace.Query | None = None
    changes: dict[str, int | str | dict[str, int]] = Field(default_factory=dict, max_length=12)
    outputs: list[Output] = Field(default_factory=list, max_length=12)
    prepare: list[Literal["sheet", "price"]] = Field(default_factory=list, max_length=2)
    other: Reference | None = None
    unitPrice: float | None = Field(default=None, gt=0, le=9999999.99, allow_inf_nan=False)
    evidence: str = Field(default="", max_length=120)
    instruction: str = Field(default="", max_length=1200)
    axis: Literal["dw", "dh"] | None = None
    delta: int | None = Field(default=None, ge=-99999, le=99999)
    colorSample: bool = False
    edits: list[weixin_quote.Edit] = Field(default_factory=list, max_length=12)
    itemNames: list[str] = Field(default_factory=list, max_length=12)
    referenceParts: list[str] = Field(default_factory=list, max_length=8)
    layout: Literal["inherit", "preview", "front", "back", "both"] = "inherit"
    appearance: dict[str, str] = Field(default_factory=dict, max_length=12)
    answer: str = Field(default="", max_length=1000)
    about: Literal["", "quote_edit"] = ""


class Plan(NamedTuple):
    row: sqlite3.Row | None = None
    reply: str = ""
    drawing: str = ""
    quote: str | float | weixin_quote.Revision | weixin_quote.SpecifiedQuote | weixin_quote.Resume | None = None
    view: bool = False
    change: dict | None = None
    design: weixin_design.Design | None = None
    render_row: sqlite3.Row | None = None
    chat: bool = False
    variant: dict | None = None
    brief: str = ""
    report: workspace.Report | None = None
    review: Tool | None = None


UNCLEAR = "还没确定是哪一单、要做什么，本次没有改动。请说客户和具体要求，或发“最近订单”核对。"
INVALID_TARGET = "没能核对要处理的订单。是继续当前单，还是换一位客户？"
DRAWINGS = {"sheet", "effect", "front", "back", "both", "view"}
RENDER_TOOLS = {"render", "front", "back", "both", "effect"}
APPEARANCE = {"ys", "texture", "zmks", "fmks", "frame_style", "trim_style_outer", "trim_style_inner",
              "zmls", "fmls", "fingerprint_lock", "sel_hys", "glass_spec"}
CHINA = timezone(timedelta(hours=8))
NEGATION = re.compile(r"不要|别|不用|取消|暂不|假如|如果|无需|不想|不需要|不再|不许|不生成|不出|不改")
PRICE = re.compile(r"报价|报个价|报下价|算价|单价|每平|报一下价|报一份价")
RENDER = re.compile(r"效果图|渲染图|渲染|成品图|实景图")
PAIR_HINT = "请分别说明哪位客户要报价、哪位要出效果图，例如“给张三报价，给李四出效果图”。本次未保存、未出图。"


def paired_request(text):
    return bool(PRICE.search(text) and RENDER.search(text))


def paired_price(tool, text):
    """Verify each subject against its own clause, including when the model reverses them."""
    if not tool.other or NEGATION.search(text) or re.search(r"改价|修改|调整|参考图|色板|反面|背面|双面|正反|线稿|订货单|明细|配件", text):
        return None
    if any(not ref.customer.strip() or ref.day or ref.previous for ref in (tool.target, tool.other)):
        return None
    customer, other = tool.target.customer, tool.other.customer
    if customer == other:
        return None
    # Do not apply a price from one half of the message to the other half.
    for split in re.finditer(r"[，,。；;、\n]|然后|同时|另外|再给|再帮|还有|顺便|以及|和", text):
        left, right = text[:split.start()], text[split.end():]
        quote, render = (left, right) if customer in left else (right, left)
        if (customer not in quote or other not in render or other in quote or customer in render
                or not PRICE.search(quote) or not RENDER.search(render) or PRICE.search(render) or RENDER.search(quote)):
            continue
        price = weixin_quote.intent(quote.replace(customer, "", 1))
        if isinstance(price, float) and tool.unitPrice in (None, price):
            return price
        if tool.unitPrice is None and not re.search(r"\d|每平|单价|元|千|百", text.replace(customer, "").replace(other, "")):
            return "ask"
    return None


def date_for(day):
    return datetime.now(CHINA).date() - timedelta(days={"今天": 0, "昨天": 1, "前天": 2}[day])


def fields(row):
    return {f["key"]: f["value"] for f in json.loads(row["content"])["fields"]}


def recent(con, uid, generation):
    # Only send the model action metadata; never enumerate customers, keys or other drafts' transcripts.
    rows = con.execute("SELECT d.active, f.action FROM focus f JOIN drafts d ON d.id=f.draft_id "
                       "WHERE d.uid=? AND d.generation=? ORDER BY f.rowid DESC LIMIT 2", (uid, generation))
    return [{"current": bool(row["active"]), "action": row["action"]} for row in rows]


def literal_customer(name, text):
    """A model-expanded name is not proof. Search by the exact spoken suffix, including collisions."""
    if name in text:
        return name
    for i in range(max(1, len(name)-len(text)), len(name)-1):
        suffix = name[i:]
        if suffix in text and suffix not in {"老板", "先生", "女士", "师傅", "客户", "公司", "项目"}:
            return suffix
    return ""


def contextual_reference(ref, text, active, *, mentions=None):
    """An echo of the active order is context, not a search for another customer's data."""
    if ref.previous or ref.pick or ref.day or ref.result or not (ref.customer or ref.door):
        return ref
    known = fields(active) if active else {}
    name = str(known.get("dhdw") or "")
    door = known.get("door_type")
    customer = ref.customer.strip()
    literal = literal_customer(customer, text) if customer else ""
    if customer and not literal:
        # A name omitted this turn can only refer to this binding's current row.
        if not name or not (customer == name or (len(customer) >= 2 and name.endswith(customer))):
            return ref
        if ref.door and ref.door != door:
            return ref
        if mentions is None:
            mentions = mentioned_customers(text, include_short=True)
        if any(not name.endswith(s) for s in mentions):
            return ref
        return Reference()
    # Keep the literal short name for ambiguity checks. Never infer a filter on a different order.
    echoed_door = ref.door == door and ref.door not in text and (not literal or name.endswith(literal))
    return ref.model_copy(update={"customer": literal, "door": "" if echoed_door else ref.door})


def ordinal(text, index):
    """Only a user-supplied list position, not a price, a dimension or a quote row."""
    digit = f"[{index}{'一二三四五六七八'[index-1]}]"
    return re.search(rf"第\s*{digit}(?!\d|[.．]\d|[项行])|(?<!\d){digit}\s*(?:号单|那单|那份)|^\s*{digit}\s*$", text)


def resolve(rows, ref, text, *, shared=None, suggest=False):
    if ref.pick:
        if not shared or ref != Reference(pick=ref.pick) or not ordinal(text, ref.pick):
            return None, INVALID_TARGET
        task, error = workspace.selected(shared[0], shared[2], ref.pick)
        if error:
            return None, error
        row = next((r for r in rows if json.loads(r["content"]).get("taskId") == task["id"]), None)
        return row or weixin_tasks.open_task(*shared, task), ""
    customer = ref.customer.strip()
    if shared and customer:
        customer = literal_customer(customer, text) or customer
    if (customer and customer not in text) or ref.door not in text or ref.day not in text:
        return None, INVALID_TARGET
    if ref.result:
        if not shared or not ref.day or ref.previous:
            return None, INVALID_TARGET
        ids = work.returned_on(shared[0], shared[2], ref.result, date_for(ref.day))
        matches = []
        for row in rows:
            if row["id"] not in ids:
                continue
            data = fields(row)
            name = str(data.get("dhdw") or "")
            if customer and not (customer == name or (len(customer) >= 2 and name.endswith(customer))):
                continue
            if not ref.door or ref.door == data.get("door_type"):
                matches.append(row)
        if len(matches) == 1:
            return matches[0], ""
        if not matches:
            return None, "没有找到那天返回且仍对应当前版本的结果。是哪位客户的哪一单？"
        return None, "那天有多单返回过这类结果。你指哪一单？\n" + "\n".join(
            weixin_orders.label(r) for r in matches[:weixin_orders.PAGE_SIZE])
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
    catalog = weixin_tasks.catalog() if shared and day else {}
    recent = []
    for row in rows:
        values = fields(row)
        name = values.get("dhdw", "")
        if customer and name != customer and not (len(customer) >= 2 and name.endswith(customer)):
            continue
        if ref.door and values.get("door_type") != ref.door:
            continue
        if day:
            draft = json.loads(row["content"])
            task = catalog.get(draft.get("taskId"))
            updated = datetime.fromtimestamp(row["updated"], CHINA).date()
            if (weixin_tasks.local_day(task.get("created_at")) if task else updated) != day:
                if not customer and not draft.get("erpVersion") and updated == day:
                    recent.append(row)
                continue
        matches.append(row)
    if shared and (customer or day):
        choices = weixin_orders.drawing_choices(customer, matches, door=ref.door, day=day)
        if suggest and (len(choices) > 1 or (customer and not choices and not matches)):
            stamp = day.isoformat() if day else ""
            query = workspace.Query(view="list", customer=customer, door=ref.door, start=stamp, end=stamp)
            if choices:
                report = workspace.listing("找到多份 ERP 绘图任务，请选序号或编号",
                                           [(t, workspace.project(t)) for t in choices], query.model_dump(exclude_defaults=True), 1)
            else:
                report = workspace.run(shared[0], shared[2], query, text)
            if report.picks:
                return None, report._replace(reply=report.reply + "\n请核对序号，本次未切换或执行。")
        matches, error = weixin_orders.match_drawings(*shared, customer, matches, choices=choices)
        if error:
            return None, error
        if not matches and customer:
            return None, f"在你的微信订单和 ERP 绘图任务中未找到“{customer}”。请核对客户名或发送 ERP 任务编号。"
        if not matches and recent:
            matches = recent
        if not matches:
            return None, f"没有找到{ref.day}建单的 ERP 任务或对应的微信草稿，未切换。"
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


def mentioned_customers(text, rows=(), *, include_short=False):
    """Check literal names locally; never send a customer directory to the model."""
    names = {fields(row).get("dhdw") for row in rows}
    names.update((task["params"] or {}).get("dhdw") or task["customer"]
                 for task in weixin_tasks.catalog().values())
    found = set()
    for name in names:
        if not isinstance(name, str) or not name:
            continue
        literal = literal_customer(name, text) if include_short else (name if name in text else "")
        if literal and (len(literal) > 1 or (literal.isascii() and literal.isalpha()
                         and re.search(r"(?<![a-zA-Z])" + re.escape(literal) + r"(?![a-zA-Z])", text))):
            found.add(literal)
    return {s for s in found if not any(other != s and other.endswith(s) for other in found)}


def can_edit_image(text):
    # A preservation clause ("其他地方不要改") is not a cancellation of the requested edit.
    text = re.sub(r"(?:其他|其它|其余|剩下的?)(?:的)?(?:地方|部分|位置|细节)?(?:都|一律)?(?:不要|不用|别|不)(?:再)?(?:改动?|调整|变动?|动)", "", text)
    return not re.search(
        r"报价|单价|计价|订单参数|生产|下单|录入|开新单|改订单|改图纸|门框[宽高]|门扇厚|"
        r"确认|取消|假如|如果|暂不|先不|(?:不要|不用|别|无需|不想)(?:再)?(?:改|调|生成|渲染|出图)|"
        r"^(?:还是)?不改|怎么办|怎么改|如何修改", text) and bool(re.search(r"\w", text))


def instruction_text(tool, text, planned):
    """Accept only an intact passage, never a rephrasing or a cropped word/price."""
    if not tool.instruction:
        return text
    if not planned or tool.name not in {*DRAWINGS, *RENDER_TOOLS, "edit", "price", "quote_info", "quote_image"}:
        raise workspace.QueryError("该工具不接受 instruction。修改订单和明细必须核对完整原话。")
    passage = tool.instruction.strip()
    separators = "，,。；;！!？?\n"
    if passage:
        for match in re.finditer(re.escape(passage), text):
            left = text[:match.start()].rstrip(" \t")
            right = text[match.end():].lstrip(" \t")
            if (left and left[-1] not in separators) or (right and right[0] not in separators):
                continue
            if (passage[0].isdigit() and re.search(r"\d\s*[，,]$", left)
                    or passage[-1].isdigit() and re.match(r"^[，,]\s*\d", right)):
                continue
            return passage
    raise workspace.QueryError("instruction 应逐字摘录本轮完整分句，保留否定和条件，不得截取词语或数字。")


def image_followup(result, text, render):
    """Keep legacy drawing responses and narrow visual clarifications on the same checked edit path."""
    if result.get("drawing") == "edit" and "tool" not in result:
        return {**result, "drawing": None, "tool": {"name": "edit"}}
    if (not render or not render.get("previousMode") or result.get("orderIntent") == "new"
            or result.get("lookup") or result.get("drawing") not in (None, "effect")):
        return result
    tool = result.get("tool")
    if tool is not None and (not isinstance(tool, dict) or tool.get("name") not in {"clarify", "effect"}
                             or tool.get("target") or tool.keys() - {"name", "target"}):
        return result
    # Some models still ask for a customer on an elliptical follow-up. Never infer an order change.
    if ((render.get("followingImage") or re.search(r"效果图|渲染图|这张图", text))
            and can_edit_image(text) and not re.search(r"订单|尺寸|线稿|换单|重新生成|参考图|[?？]", text)
            and re.search(r"线条|竖条|条纹|纹理|花纹|装饰|高光|反光|光泽|阴影|质感|色调", text)
            and re.search(r"(?:再|改|调|弄|做|稍微|稍|更).{0,5}(?:一?点|一?些|一点儿|一点点|一档)", text)):
        # Visual feedback is not permission to write a new style to the production door.
        if any(f["key"] not in {"zmks", "fmks"} for f in result["fields"]):
            return {"fields": [], "questions": [], "tool": {"name": "clarify"}}
        return {"fields": [], "questions": [], "tool": {"name": "edit"}}
    return result


def render_proposal(result, render, *, readonly=False):
    """Normalize compatible model outputs into a single non-writing proposal."""
    tool = result.get("tool")
    if (result.get("questions") or result.get("lookup") or result.get("orderIntent") in ("new", "clarify")
            or ("tool" in result and not isinstance(tool, dict))):
        return result
    fields = {f["key"]: f["value"] for f in result["fields"]}
    if not fields or not fields.keys() <= APPEARANCE:
        return result
    if not tool:
        # The model returned only visual fields while discussing a delivered image.
        if not readonly and (not render or not (render.get("followingImage") or render.get("mode"))):
            return result
        if not readonly and result.get("orderIntent") == "update":
            return result
        tool = {"name": "render"}
    if tool.get("name") not in (*RENDER_TOOLS, "edit") or tool.get("appearance"):
        return result
    return {**result, "fields": [], "tool": {**tool, "appearance": fields}}


def grounded_appearance(values, text):
    # Only literal, bounded appearance values may replace a field in the temporary copy.
    for key, value in values.items():
        if key not in APPEARANCE or not isinstance(value, str) or not value.strip() or len(value) > 120:
            return False
        pattern = re.escape(value.strip())
        if value[0].isdigit():
            pattern = r"(?<![a-zA-Z0-9.])" + pattern
        if value[-1].isdigit():
            pattern += r"(?!\d|\.\d)"
        if not re.search(pattern, text):
            return False
    return True


def valid_chat(tool, result):
    if tool.model_dump(exclude_defaults=True).keys() - {"name", "answer"}:
        return False
    if not tool.answer.strip() or any(result.get(k) for k in ("lookup", "fields", "questions", "drawing", "orderIntent")):
        return False
    return not re.search(r"https?://|已(?:经)?(?:为你|帮你|成功)?(?:保存|修改|同步|提交|生成|删除|切换|下单|创建|发送|报价|渲染)|"
                         r"报价合计|[0-9]\s*元|确认报价|确认生成效果图", re.sub(r"\s+", "", tool.answer), re.I)


def resume_work(con, uid, generation, text, tool):
    pending = work.entries(con, generation)
    if tool.name == "unfinished":
        return Plan(reply=work.listing(pending.values()))
    ref = tool.target
    rows = con.execute("SELECT d.*, f.rowid AS visited FROM drafts d LEFT JOIN focus f ON f.draft_id=d.id "
                       "WHERE d.uid=? AND d.generation=? ORDER BY f.rowid DESC", (uid, generation)).fetchall()
    names = mentioned_customers(text, rows, include_short=True)
    if not ref.customer and names:
        if len(names) != 1 or ref.previous or ref.pick:
            return Plan(reply=INVALID_TARGET)
        ref = ref.model_copy(update={"customer": next(iter(names))})
    if ref.previous or ref.pick:
        row, error = resolve(rows, ref, text, shared=(con, uid, generation))
        if error:
            return Plan(reply=error)
        matches = [row] if row["id"] in pending else []
    else:
        customer = literal_customer(ref.customer, text)
        if (ref.customer and not customer) or ref.door not in text or ref.day not in text:
            return Plan(reply=INVALID_TARGET)
        matches = []
        for row in rows:
            item = pending.get(row["id"])
            if not item or (ref.day and work.day(item) != date_for(ref.day)):
                continue
            values = fields(row)
            name = str(values.get("dhdw") or "")
            if customer and not (name == customer or len(customer) >= 2 and name.endswith(customer)):
                continue
            if not ref.door or values.get("door_type") == ref.door:
                matches.append(row)
    if not matches:
        return Plan(reply="没有找到对应的未完成报价，可能已完成、取消、过期或原单有变化。未切换订单。")
    if len(matches) > 1:
        return Plan(reply=work.listing([pending[row["id"]] for row in matches]) + "\n要继续哪位客户、哪种门？")
    row, = matches
    rate = tool.unitPrice
    if rate is not None and weixin_quote.intent(text) != rate:
        return Plan(reply="请核对门体每平方米的单价，未更改上次的试算。")
    payload = pending[row["id"]]["payload"]
    return Plan(row, quote=weixin_quote.Resume(payload, rate) if payload else rate or "ask")


def plan(con, uid, generation, text, result, labels, *, unresolved=False, render=None, planned=False, subject=None):
    """Resolve one tool call without modifying any ERP order."""
    try:
        tool = Tool.model_validate(result["tool"])
    except ValidationError:
        return Plan(reply=UNCLEAR)
    name, target = tool.name, tool.target
    instruction = instruction_text(tool, text, planned)
    if subject is not None:
        if (not planned or subject["uid"] != uid or subject["generation"] != generation
                or target != Reference() or tool.other or name == "tasks"):
            return Plan(reply=INVALID_TARGET)
        owner = str(fields(subject).get("dhdw") or "")
        if any(not owner.endswith(n) for n in mentioned_customers(text, include_short=True)):
            return Plan(reply="这一步点名的客户与引用的订单不一致。")
    if target.result and name in {"resume", "unfinished", "orders", "quote_count"}:
        return Plan(reply=UNCLEAR)
    if tool.evidence and (name != "price" or tool.unitPrice is None):
        return Plan(reply=UNCLEAR)
    trial_sheet = planned and name == "sheet" and bool(tool.changes)
    if tool.outputs or (tool.changes and name != "dxf" and not trial_sheet) or name == "deliver":
        return Plan(reply=UNCLEAR)
    if name == "dxf" or trial_sheet:
        if (tool.model_dump(exclude_defaults=True).keys() - {"name", "target", "changes"}
                or any(result.get(k) for k in ("fields", "questions", "drawing", "lookup", "orderIntent"))):
            return Plan(reply=UNCLEAR)
        single = {"tool": {"name": "open", "target": target.model_dump()}, "fields": [], "questions": []}
        resolved = plan(con, uid, generation, text, single, labels, unresolved=unresolved,
                        planned=planned, subject=subject)
        return Plan(resolved.row, drawing="plan_sheet" if trial_sheet else "dxf") if resolved.row else resolved
    if tool.prepare and name != "review":
        return Plan(reply=UNCLEAR)
    if name == "review":
        if (tool.model_dump(exclude_defaults=True).keys() - {"name", "query", "target", "unitPrice", "prepare"}
                or any(result.get(k) for k in ("fields", "questions", "drawing", "lookup", "orderIntent"))
                or len(set(tool.prepare)) != len(tool.prepare)):
            return Plan(reply=UNCLEAR)
        if tool.unitPrice is not None and ("price" not in tool.prepare or weixin_quote.intent(text) != tool.unitPrice):
            raise workspace.QueryError("审单试算只可使用本条明确的统一门体每平单价。价格不清楚应追问。")
        if tool.query is not None:
            if target != Reference() or tool.query.view not in {"overview", "list"}:
                raise workspace.QueryError("批量审单只用 query 列表条件，单张审单只用 target。")
            if any(name not in tool.query.customer and name not in tool.query.project
                   for name in mentioned_customers(text, include_short=True)):
                raise workspace.QueryError("不能省略用户指定的客户。请在 query 中填写本轮所说的客户，或单独审单。")
            query = tool.query.model_copy(update={"view": "list"})
            report = workspace.run(con, generation, query, text, suggest=False)
            return Plan(report=report, review=tool)
        # Resolve a single order through the same ownership, pick and disambiguation checks as open.
        single = {"tool": {"name": "open", "target": target.model_dump()}, "fields": [], "questions": []}
        resolved = plan(con, uid, generation, text, single, labels, unresolved=unresolved, planned=planned)
        return Plan(resolved.row, review=tool) if resolved.row else resolved
    if name in {"resume", "unfinished"}:
        allowed = {"name", "target", "unitPrice"} if name == "resume" else {"name"}
        if (tool.model_dump(exclude_defaults=True).keys() - allowed
                or any(result.get(k) for k in ("fields", "questions", "drawing", "lookup", "orderIntent"))):
            return Plan(reply=UNCLEAR)
        return resume_work(con, uid, generation, text, tool)
    if name == "tasks":
        if (tool.model_dump(exclude_defaults=True).keys() - {"name", "query"}
                or any(result.get(k) for k in ("fields", "questions", "drawing", "lookup", "orderIntent"))):
            return Plan(reply=UNCLEAR)
        report = workspace.run(con, generation, tool.query or workspace.Query(), text)
        return Plan(reply=report.reply, report=report)
    if tool.query is not None:
        return Plan(reply=UNCLEAR)
    if tool.about and name != "clarify":
        return Plan(reply=UNCLEAR)
    variant = None
    if name == "render" or tool.appearance or tool.layout != "inherit":
        if (name not in (*RENDER_TOOLS, "edit") or tool.referenceParts or tool.colorSample
                or not grounded_appearance(tool.appearance, instruction) or not can_edit_image(instruction)
                or len(instruction) > 1200 or (name != "render" and tool.layout != "inherit")):
            return Plan(reply=UNCLEAR)
        variant = {"values": tool.appearance, "brief": instruction.strip()}
        if name in {"render", "edit"}:
            name = {"inherit": "inherit", "preview": "effect"}.get(tool.layout, tool.layout)
    if (name == "clarify" and tool.answer.strip() and len(tool.answer) <= 140
            and not re.search(r"https?://|确认|已|[0-9]\s*元|验证码|绑定码|密码|密钥", tool.answer, re.I)
            and not tool.model_dump(exclude_defaults=True).keys() - {"name", "answer", "about"}
            and not any(result.get(k) for k in ("fields", "questions", "drawing", "lookup", "orderIntent"))):
        return Plan(reply=tool.answer.strip(), chat=True)
    if (name == "clarify" and render and render.get("previousMode") and not unresolved
            and target == Reference() and not tool.other and not re.search(r"报价|单价|线稿|查单", text)
            and (re.search("这张|刚才那张|效果图|渲染图", text)
                 or (render.get("followingImage") and re.search("外观|看起来", text)))):
        return Plan(reply="是想调整刚才那张效果图吗？想改哪个位置、改成什么样？图和订单都还没改。")
    if (name == "clarify" or result["fields"] or result["questions"] or result.get("drawing")
            or (tool.colorSample and name not in {"effect", "front", "back", "both"})
            or (tool.referenceParts and (tool.colorSample or name not in {"effect", "front", "back"}))
            or (tool.edits and name != "quote_edit")
            or (tool.itemNames and name != "quote_items")
            or result.get("orderIntent") in ("new", "clarify")
            or (tool.other and name not in {"compare", "quote_and_render"})
            or (tool.unitPrice is not None and name not in {"price", "quote_and_render"})
            or (tool.answer and name != "chat")
            or ((tool.axis or tool.delta is not None) and name != "resize")):
        return Plan(reply=UNCLEAR)
    if name == "chat":
        return Plan(reply=tool.answer.strip(), chat=True) if valid_chat(tool, result) else Plan(reply=UNCLEAR)
    if not planned and paired_request(text) and name != "quote_and_render":
        return Plan(reply=PAIR_HINT)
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

    rows = con.execute("SELECT d.*, f.rowid AS visited, f.action FROM drafts d LEFT JOIN focus f ON f.draft_id=d.id "
                       "WHERE d.uid=? AND d.generation=? ORDER BY f.rowid DESC, d.updated DESC",
                       (uid, generation)).fetchall()
    shared = name in {"open", "lookup", "sheet", "front", "back", "both", "effect", "inherit", "edit", "view", "revise", "resize",
                      "price", "quote_items", "quote_info", "quote_image", "quote_edit", "compare"}
    names = mentioned_customers(text, rows)
    active = next((r for r in rows if r["active"]), None)
    active_name = fields(active).get("dhdw") if active else None
    if (shared or name in {"darken", "lighten"}) and name != "sheet" and not unresolved:
        target = contextual_reference(target, text, active)
    if active_name in names and len(names) > 1 and re.search(
            re.escape(active_name) + r"(?:的?这?单子?)?(?:先|暂时)?(?:放|搁|等一下|暂停|不管)", text):
        names.remove(active_name)
    # An omitted target is valid for the current order. Still resolve an explicit
    # name through the catalog, even when it matches the active customer's name:
    # the same customer may have several drawings.
    if (subject is None and shared and not target.customer and not target.day and not target.previous and not target.pick
            and len(names) == 1 and (planned or active_name not in names or variant)):
        target = target.model_copy(update={"customer": next(iter(names))})
    if unresolved and not (target.customer.strip() or target.door or target.day or target.previous or target.pick):
        return Plan(reply="没有匹配到指定订单，请核对客户名或 ERP 任务编号。")
    # An omitted date filter may describe the last delivered result, not an
    # order's creation. It must never silently switch to another customer.
    days = [d for d in ("昨天", "前天") if d in text]
    output_kind = {"edit":"render", "view":"render", "quote_image":"quote", "quote_info":"quote"}.get(name)
    if subject is None and active and output_kind and target == Reference() and len(days) == 1:
        matches = work.returned_on(con, generation, output_kind, date_for(days[0]))
        if active["id"] in matches:
            target = Reference(result=output_kind, day=days[0])
    refs = (target, tool.other)
    if any(day in text and not any(ref and ref.day == day for ref in refs) for day in ("昨天", "前天")):
        return Plan(reply=UNCLEAR)
    if re.search(r"老板|先生|女士|师傅", text) and not any(ref and ref.customer for ref in refs):
        return Plan(reply=UNCLEAR)
    for customer in names:
        if not any(ref and ref.customer and customer.endswith(literal_customer(ref.customer, text) or ref.customer) for ref in refs):
            return Plan(reply="请核对要处理的是哪位客户：" + "、".join(sorted(names)[:5]) + "？本次未操作。")
    rows = weixin_tasks.unique(rows)
    if name == "quote_and_render":
        price = paired_price(tool, text)
        if not price:
            return Plan(reply=PAIR_HINT)
        binding = con, uid, generation
        quote_row, error = resolve(rows, target, text, shared=binding)
        if error:
            return Plan(reply=error + "\n两项请求都未执行。")
        render_row, error = resolve(rows, tool.other, text, shared=binding)
        if error:
            return Plan(reply=error + "\n两项请求都未执行。")
        if quote_row["id"] == render_row["id"]:
            return Plan(reply=PAIR_HINT)
        return Plan(quote_row, quote=price, render_row=render_row)
    if subject is not None:
        row, error = subject, ""
    else:
        row, error = resolve(rows, target, text, shared=(con, uid, generation) if shared else None, suggest=True)
    if isinstance(error, workspace.Report):
        return Plan(reply=error.reply, report=error)
    if error:
        return Plan(reply=error)
    if name == "compare":
        other, error = resolve(rows, tool.other or Reference(previous=True), text, shared=(con, uid, generation))
        if error or other["id"] == row["id"]:
            return Plan(reply=error or "这两个条件指向同一单，请指定另一位客户或门型。")
        return Plan(reply=compare(row, other, labels))
    if name == "open":
        return Plan(row, view=True)
    if name == "lookup":
        return Plan(row) if result.get("lookup") else Plan(reply=UNCLEAR)
    if name == "revise":
        return Plan(row)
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
    if name == "edit":
        if unresolved or not can_edit_image(instruction):
            return Plan(reply="没能确定要改的效果图，本次未改图或修改订单。请核对客户和改图要求。")
        # Resolution establishes the binding and order. Never borrow the former focus's image.
        image = con.execute("SELECT task_id,back_id FROM effects WHERE draft_id=?", (row["id"],)).fetchone()
        if not image or not (image["task_id"] or image["back_id"]):
            return Plan(reply="这单还没有可修改的图，请先发“生成效果图”。")
        # A look-up or a quotation may have intervened since the image. A
        # verified edit base permits a proposal, never permission to run it.
        returned = planned and row["active"] and con.execute(
            "SELECT 1 FROM agent_outputs WHERE generation=? AND draft_id=? AND turn=? AND kind='render'",
            (generation, row["id"], json.loads(row["content"])["turn"])).fetchone()
        if (not returned and target.result != "render" and not (row["active"] and (render or {}).get("followingImage"))
                and not re.search(r"图|渲染|刚才那张|上一?张", text)):
            return Plan(reply="是想修改上次的效果图，还是改订单参数？本次未改动。")
        return Plan(row, drawing="edit", brief=instruction)
    if variant:
        # Inherit from the resolved customer's own version, never from the chat's old focus.
        if name == "inherit":
            state = con.execute("SELECT display,offer,expires FROM effects WHERE draft_id=?", (row["id"],)).fetchone()
            mode = state["display"] if state else "preview"
            if state and state["offer"] and state["expires"] > time.time():
                mode = state["offer"].partition(":")[0]
            name = "effect" if mode == "preview" else mode
        return Plan(row, drawing=name, variant=variant)
    if NEGATION.search(instruction):
        return Plan(reply=UNCLEAR)
    if tool.referenceParts:
        staged = planned and render and (render.get("uploads") or
                                         (row["active"] and (render.get("attached") or render.get("hasSwatch"))))
        if ((not staged and not re.search(r"图|照|参考|款式|造型|样子|风格|就用这|素材", instruction))
                or any(part not in weixin_design.PARTS for part in tool.referenceParts)):
            return Plan(reply="请说明要参考图片的哪个部分，例如门扇款式、门框或纹理。")
        return Plan(row, design=weixin_design.Design(tool.referenceParts, name, instruction[:500]))
    if name in {"darken", "lighten"}:
        if planned and row["active"] and (render or {}).get("mode"):
            return Plan(row, drawing="dark" if name == "darken" else "light")
        darker = bool(re.search(r"加深|压暗|[调偏更再稍点些]深|[深暗](?:一?[点些]|一度)|(?:明度|亮度).{0,5}[降低下压]", text))
        lighter = bool(re.search(r"提亮|[调偏更再稍点些]浅|[浅亮](?:一?[点些]|一度)|(?:明度|亮度).{0,5}[升高上提]", text))
        if (not row["active"] or darker == lighter or darker != (name == "darken")
                or re.search(r"色号|生产|报价|改订单|确认|[?？]|\d", text)):
            return Plan(reply=UNCLEAR)
        return Plan(row, drawing="dark" if darker else "light")
    if name in DRAWINGS:
        if name == "sheet":
            # A sheet for a linked order is a read. An unlinked draft could
            # be published by drawing it, so keep the explicit request there.
            readonly = planned and json.loads(row["content"]).get("taskId")
            if (not readonly and not re.search("画|绘|稿|图|单子|订单|订货单", instruction)
                    or re.search("改成|换成|调整|修改|增加|减少|确认|报价", instruction)):
                return Plan(reply=UNCLEAR)
        if (not planned and name in {"sheet", "effect"} and re.search(r"线稿|订货单|订单", text)
                and re.search("效果图|渲染图", text)):
            return Plan(reply=UNCLEAR)
        return Plan(row, drawing=name, brief=instruction if name in RENDER_TOOLS else "")
    if name in {"quote_info", "quote_image"}:
        return Plan(row, quote="info" if name == "quote_info" else "view")
    if instruction != text:
        full_price = weixin_quote.intent(text)
        if full_price == "custom" or (isinstance(full_price, float) and full_price != tool.unitPrice):
            raise workspace.QueryError("报价口径与摘录不一致，请核对完整原话中的计价条件。")
    text = instruction
    if target.pick and (match := ordinal(text, target.pick)):
        text = text[:match.start()] + text[match.end():]
    price = weixin_quote.intent(text)
    if price in {"cancel", "custom", "confirm"} or not tool.unitPrice:
        return Plan(row, quote="custom" if price == "custom" else "ask")
    if tool.evidence:
        # Only the quoted price fragment, never the model's interpretation alone.
        if (not weixin_quote.trial_rate(text, tool.evidence, tool.unitPrice)
                or (isinstance(price, float) and price != tool.unitPrice)):
            raise workspace.QueryError("单价证据与本轮不符。请摘录完整的每平单价和单位，无法核对时只追问单价。")
        return Plan(row, quote=tool.unitPrice)
    # Colloquial "按1500重新算" still needs one unambiguous price from this turn, never a guessed dimension.
    if price != tool.unitPrice:
        follow_up = (row["active"] and "action" in row.keys() and row["action"] in {"price", "quote_info", "quote_image"}
                     and re.fullmatch(r"(?:那|改成|换成)?按\s*\d+(?:\.\d+)?(?:元)?(?:呢|吧)?[?？。]?", text))
        if not follow_up and not re.search(r"按\s*[¥￥]?\d+(?:\.\d+)?(?:元)?\s*(?:重新|再)?(?:算|报|计价)", text):
            return Plan(row, quote="ask")
        price = weixin_quote.intent(re.sub(r"按\s*(?=[¥￥]?\d)", "单价", text))
    return Plan(row, quote=price if price == tool.unitPrice else "ask")
