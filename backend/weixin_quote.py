"""One reviewed Weixin draft -> ERP quote preview -> explicit confirmation -> JPEG."""
import json
import logging
import re
import secrets
import subprocess
import tempfile
import time
import unicodedata
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cn2an import cn2an
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

import weixin_tasks
import weixin_work as work
from quote_models import QuoteCreate
from quote_routes import accessory_db, quote_db
from quote_template_renderer import render_quote_template_artifacts
from weixin_quote_edit import (Edit, Revision, SpecifiedQuote, NeedDetail, NeedRow, HINT, apply_changes,
                               display_name, resolve_edits, row_answer, row_index, source_index)

RULES = Path(__file__).with_name("weixin_quote.cjs")
UNIT = r"(?:平方米|平方|平米|m2|[平方](?!板|开|移|管|格|钢|柱|形|面|门))"
NUMBER = r"\d+(?:\.\d+)?"
EXPIRED = "没有有效的待确认报价，请重新发送“报价，单价1000元/平方”等要求。"


@dataclass(frozen=True)
class Resume:
    payload: str
    rate: float | None = None


@dataclass
class Result:
    reply: str
    offer: dict | None = None
    image: bytes | None = None
    quote_id: int | None = None
    row_options: dict | None = None
    needs_rate: bool = False
    total: int | None = None
    trial: dict | None = None


def init_log(con):
    # Keep a receipt for every confirmed version, not just the latest pending/saved offer.
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='quote_log'").fetchone():
        con.execute("CREATE TABLE quote_log (request_key TEXT PRIMARY KEY, draft_id TEXT, turn INTEGER, "
                    "quote_id INTEGER, saved_at TEXT)")
        con.execute("CREATE INDEX quote_versions ON quote_log(draft_id, turn, quote_id)")
        con.execute("INSERT INTO quote_log SELECT q.request_key, q.draft_id, json_extract(d.content,'$.turn'), "
                    "q.quote_id, q.saved_at FROM quote_offers q JOIN drafts d ON d.id=q.draft_id "
                    "WHERE q.quote_id IS NOT NULL")
    con.execute("DELETE FROM quote_log WHERE draft_id NOT IN (SELECT id FROM drafts)")


def previous_for(con, row, draft):
    if not row:
        return None
    return (con.execute("SELECT * FROM quote_offers WHERE draft_id=?", (row["id"],)).fetchone()
            or con.execute("SELECT * FROM quote_log WHERE draft_id=? AND turn=? ORDER BY quote_id DESC LIMIT 1",
                           (row["id"], draft["turn"])).fetchone())


def editable_for(con, row, previous):
    """Only for editing/inspection. Confirmation always uses previous_for, never a checkpoint."""
    if previous and not previous["quote_id"] and previous["expires"] > time.time():
        return previous
    entry = work.entries(con, row["generation"]).get(row["id"])
    if entry and entry["payload"]:
        return Resume(entry["payload"])
    return previous


def follow_up(con, draft_id, previous, text):
    if not previous:
        return None
    question = con.execute("SELECT * FROM quote_questions WHERE draft_id=? AND request_key=? AND expires>?",
                           (draft_id, previous["request_key"], int(time.time()))).fetchone()
    if not question:
        return None
    decision = quote_control(text, pending=True)
    if decision == "confirm":
        return "还未核对要修改的行号。\n" + question["reply"]
    if decision == "cancel":
        return "cancel"
    details = json.loads(question["details"])
    number = row_answer(text, details["options"])
    if number is not None:
        edits = [Edit.model_validate(e) for e in details["edits"]]
        return Revision(question["command"], edits, answer=number, semantic=details.get("semantic", False),
                        visible_rows=tuple(details.get("visible_rows", [])), prior=details.get("prior", ""))
    return None


def rate_answer(text, *, explicit=False):
    """A single amount in response to a specific unit-price question, never a new intent."""
    value = unicodedata.normalize("NFKC", text).lower().strip().rstrip("。!！").strip()
    if len(value) > 64 or re.search(r"\d\s+\d", value):
        return None
    value = re.sub(r"\s+", "", value)
    if explicit and "单价" not in value and not re.search(UNIT, value):
        return None
    # The field label may precede or follow the amount. Keep the entire amount
    # anchored: a dimension, accessory, second number or negation must not pass.
    value = re.sub(r"(?:门体)?单价$", "", value)
    match = re.fullmatch(
        rf"(?:门体)?(?:单价)?(?:(?:每|一){UNIT})?(?:按|是|为|:)?[¥￥]?"
        rf"([0-9]{{1,7}}(?:\.[0-9]{{1,2}})?|[零〇一二两三四五六七八九十百千万]+(?:点[零一二三四五六七八九]{{1,2}})?)"
        rf"元?((?:/|一|每)?{UNIT})?", value)
    if not match:
        return None
    amount, unit = match.groups()
    if amount.isascii():
        rate = float(amount)
    else:
        # In spoken prices the last 一 may be the classifier in 一平, not a digit.
        if (unit and unit.startswith(("平", "方"))
                and re.search(r"[百千万][一二两三四五六七八九]一$", amount)):
            amount = amount[:-1]
        try:
            rate = float(cn2an(amount, "normal"))
        except (ValueError, KeyError, IndexError):
            return None
    return rate if 0 < rate <= 9999999.99 else None


def pending_rate(con, generation, active, slot, text):
    if slot == "unitPrice":
        return rate_answer(text)
    if slot or not active:
        return None
    # After an interruption or a repeated price, require a labelled amount
    # and a recent quote still in focus on this exact drawing revision.
    amount = rate_answer(text, explicit=True)
    if amount is None:
        return None
    entry = work.entries(con, generation).get(active["id"])
    if not entry or entry["updated"] <= time.time() - 3600:
        return None
    if entry["payload"] and not con.execute(
            "SELECT 1 FROM quote_offers WHERE draft_id=? AND quote_id IS NULL AND needs_edit=0 AND expires>?",
            (active["id"], int(time.time()))).fetchone():
        return None
    focus = con.execute("SELECT action FROM focus WHERE draft_id=?", (active["id"],)).fetchone()
    if focus and focus["action"] in {"quote_image", "quote_info", "price", "resume"}:
        return amount
    return None


def same_preview(previous, rate):
    """Replaying a question or the same rate must not reset the approval clock."""
    if (not previous or previous["quote_id"] or previous["needs_edit"]
            or previous["expires"] <= time.time()):
        return False
    if rate is None:
        return True
    group, = json.loads(previous["payload"])["doorGroups"]
    return any(item.get("pricingRole") == "mainDoor" and item["unitPrice"] == rate for item in group["items"])


def trial_rate(text, evidence, price):
    """The supplied fragment may disambiguate a price, never crop a number or use a bare dimension."""
    numbers = r"[\d.零〇一二两三四五六七八九十百千万点]"
    if not evidence.strip():
        return False
    for match in re.finditer(r"(?<!" + numbers + ")" + re.escape(evidence) + "(?!" + numbers + ")", text):
        before = unicodedata.normalize("NFKC", text[:match.start()]).rstrip()
        if re.search(r"[-+−负]$", before) or (evidence.lstrip()[0].isdigit() and re.search(r"\d\s*[,.]$", before)):
            continue
        if evidence.rstrip()[-1].isdigit() and re.match(r"\s*[,.，．]\s*\d", text[match.end():]):
            continue
        break
    else:
        return False
    unit = re.search(UNIT, unicodedata.normalize("NFKC", evidence).lower())
    return bool(unit and (intent(evidence) == price or rate_answer(evidence) == price))


def direct_price(text):
    """Only a standalone price command can skip semantic customer resolution."""
    value = re.sub(r"[\s,，]", "", unicodedata.normalize("NFKC", text).lower()).strip("。!.")
    return bool(re.fullmatch(
        rf"(?:给这单|这个|这单|本单)?(?:报价单?|报个价)?(?:生成一个)?(?:门体)?(?:单价|每{UNIT})?"
        rf"(?:改成|换成|改为|按|是|为|:)?[¥￥]?{NUMBER}元?(?:(?:/|一|每)?{UNIT})?(?:帮我算一下)?", value))


def quote_control(text, pending=False):
    """Only standalone controls can bypass the planner or consume a pending question."""
    value = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).lower()).strip("。!,.")
    if value in {"确认报价", "确认保存报价", "确认生成报价单"} or (pending and value == "确认"):
        return "confirm"
    if value in {"取消报价", "取消报价单"} or (pending and value in {"取消", "不用了", "先不生成"}):
        return "cancel"
    return None


def intent(text, pending=False):
    """Price inputs must come from this message, never a dimension, prior chat or model guess."""
    command = quote_control(text, pending)
    if command:
        return command
    value = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).lower()).strip("。!,.")
    if value in {"查看报价单", "查看报价", "重发报价单", "再发一次报价单"}:
        return "view"
    # A unit price alone can be a follow-up to a request for a quote.
    price = re.search(rf"(?:每{UNIT}(?:单价)?(?:按|算|是)?[¥￥]?{NUMBER}|{NUMBER}元?(?:/|一|每)?{UNIT})", value)
    if not price and not re.search(r"报价|报个价|报一下价|单价|算价|多少钱|算下价格|总价", value):
        return None
    if re.search(r"别报|不报|不要|不用|取消|先别|暂不", value):
        return "cancel"
    if re.search(r"门框面积|门套单价|包套单价|分开算|另算|(?<!不)含税|(?<!不)含木箱|不含配件|只算|全包价|/樘|每樘|每扇|/扇", value):
        return "custom"
    if re.search(r"(?:改成|改为|换成|换为|改用|新增|加上)(?!单价|按|[¥￥]?\d)", value):
        return "ask"
    numbers = re.findall(NUMBER, value.replace("m2", ""))
    if len(numbers) != 1 or re.search(r"[-+~−负]|\d(?:万|千|折|%|mm|毫米|樘|扇)|[宽高]\d", value):
        return "ask"
    if not price and not re.search(rf"单价(?:改成|换成|改为|按|是|为|:)?[¥￥]?{NUMBER}", value):
        return "ask"
    if not re.fullmatch(r"\d{1,7}(?:\.\d{1,2})?", numbers[0]) or float(numbers[0]) <= 0:
        return "ask"
    return float(numbers[0])


def snapshot(previous):
    if isinstance(previous, Resume):
        return QuoteCreate.model_validate_json(previous.payload).model_dump()
    if not previous:
        raise NeedDetail("这单还没有微信报价。请先发门体单价，例如“单价1200元/平方”。")
    if previous["quote_id"]:
        payload = quote_db.get_by_id(previous["quote_id"])
        if (not payload or payload.get("weixinRequest") != previous["request_key"]
                or payload["updatedAt"] != previous["saved_at"]):
            raise NeedDetail("原报价已删除或修改，请在 ERP 报价历史中核对。")
        return QuoteCreate.model_validate(payload).model_dump()
    if previous["expires"] <= time.time():
        raise NeedDetail(EXPIRED)
    return json.loads(previous["payload"])


def context(previous):
    """Only active quote row identifiers and values, never other customers' offers."""
    try:
        group, = snapshot(previous)["doorGroups"]
    except (NeedDetail, ValueError, KeyError):
        return None
    return {"mode": group["pricingMode"], "doors": group["doorQuantity"],
            "rows": [[i, display_name(row),
                      row["unit"], row.get("quantity"), row["unitPrice"]]
                     for i, row in enumerate(group["items"][:30], 1)]}


def preflight(previous, revision):
    """Validate against a disposable copy; no calculations, saves or approval tokens."""
    if not previous:
        return None
    try:
        quote = snapshot(previous)
    except NeedDetail:
        return None  # A changed or expired snapshot cannot be fixed by the model.
    group, = quote["doorGroups"]
    try:
        apply_changes(quote, resolve_edits(revision, group["items"]))
    except NeedRow:
        return None  # The existing row picker remembers all other edits.
    except NeedDetail as exc:
        return {"error": str(exc), "quote": context(previous),
                "attempt": [e.model_dump(exclude_defaults=True) for e in revision.edits]}
    return None


def preview(app, form, task_id, price, previous=None, *, simulation=False, accessories=None):
    update = {}
    quote = None
    revision = price if isinstance(price, Revision) and price.semantic else None
    specified = isinstance(price, SpecifiedQuote)
    if specified:
        update["billableItems"] = price.items
        price = price.rate
    resuming = isinstance(price, Resume)
    if resuming or isinstance(price, Revision) or (previous and (previous["quote_id"] or previous["expires"] > time.time())):
        quote = snapshot(price if resuming else previous)
        group, = quote["doorGroups"]
        if quote["customerName"] != form["dhdw"] or group["taskId"] != task_id:
            raise NeedDetail("报价与当前图纸不一致，请先核对客户和任务。")
        if resuming:
            edits = [Edit(op="set", target="门体", price=price.rate)] if price.rate else []
        elif isinstance(price, Revision):
            edits = resolve_edits(price, group["items"])
        else:
            edits = [Edit(op="set", target="门体", price=price)]
        update["before"] = deepcopy(group)
        update["basis"] = apply_changes(quote, edits) if edits else None
        update["edited"] = group
        price = next(r["unitPrice"] for r in group["items"] if r.get("pricingRole") == "mainDoor")
    metrics = None
    if update.get("basis") == "framePlusTrim" or (form.get("has_inner") and any(form.get(k) for k in (
        "has_outer", "has_outer_portal", "has_outer_portal2", "has_outer_landscape"
    ))):
        metrics = app.weixin_trim_metrics(form)
    if accessories is None:
        accessories = [] if quote or specified else accessory_db.get_all()
    request = {"form": form, "accessories": accessories,
               "metrics": metrics, "price": price, **update}
    raw = subprocess.run(["node", str(RULES)], input=json.dumps(request), capture_output=True,
                         encoding="utf8", check=True, timeout=10)
    calculated = json.loads(raw.stdout)
    group = calculated["group"]
    group["taskId"] = task_id
    quote = QuoteCreate(customerName=form["dhdw"], projectName=form.get("gdmc", ""),
                        quoteDate=datetime.now(timezone(timedelta(hours=8))).date().isoformat(),
                        noticeText=quote["noticeText"] if quote else calculated["notice"], doorGroups=[group]).model_dump()
    calculated["revised"] = "edited" in update
    calculated["specified"] = specified
    calculated["simulation"] = simulation
    if resuming:
        calculated["changes"] = ["续办上次未保存的明细，已重新核算，请重新核对后确认。"]
    if revision:
        # Show the ERP's resolved references, not the model's claim about what changed.
        before = update["before"]["items"]
        changes = []
        for original, edit in zip(revision.edits, edits, strict=True):
            if edit.op == "regroup":
                indices = [source_index(source, before) for source in edit.sources]
                sources = "、".join(f"{i+1:02d} {display_name(before[i])}" for i in indices)
                changes.append(f"重组：原 {sources} → {len(edit.items)} 项")
            elif edit.op == "add":
                for n, item in enumerate(group["items"], 1):
                    if item["productName"] == edit.label:
                        changes.append(f"新增：{n:02d} {edit.label}")
            elif edit.op in {"set", "remove", "rename"}:
                n = row_index(edit.target, before)
                action = {"set":"调整", "remove":"移除", "rename":"更名"}[edit.op]
                source = f"（“{original.target}”）" if original.row is not None else ""
                changes.append(f"{action}：原 {n+1:02d} {display_name(before[n])}{source}")
        if isinstance(previous, Resume):
            changes.insert(0, "接续上次未保存的明细，已重新核算。")
        calculated["changes"] = changes
    offer = None if simulation else {"payload": quote, "key": secrets.token_hex(16)}
    return Result(format_preview(form, quote, calculated), offer, total=calculated["total"],
                  trial=quote if simulation else None)


def audit_items(form, group, *, specified=False):
    """Flag possible omissions and overlapping charges, never invent a billable item."""
    def normal(value):
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or "")).casefold())

    lines = []
    count = re.fullmatch(r"(\d+)\s*樘?", str(form.get("sl") or "").strip())
    if count and int(count[1]) != group["doorQuantity"]:
        lines.append(f"图纸 {count[1]} 樘，报价 {group['doorQuantity']} 樘，数量不同")
    items = [(i, normal(row.get("productName"))) for i, row in enumerate(group["items"], 1)
             if not row.get("pricingRole") and row.get("unitPrice", 0) > 0]
    seen = {}
    for i, name in items:
        for part in set(re.split(r"[+、]", name)):
            if not part:
                continue
            if part in seen:
                lines.append(f"第 {seen[part]}、{i} 项可能重复计费（{part[:32]}）")
            seen[part] = i
    if not specified:
        names = [normal(row.get("productName")) for row in group["items"] if not row.get("pricingRole")]
        accessories = dict.fromkeys(str(form.get(k) or "").strip() for k in ("fingerprint_lock", "zmls", "fmls"))
        for value in accessories:
            key = normal(value)
            if key in {"", "无", "不配", "无拉手", "标配", "标配拉手", "无指纹锁"}:
                continue
            if not any(key in name or (len(name) >= 3 and name in key) for name in names):
                lines.append(f"图纸有“{value[:36]}”，明细未找到同名项，请核对是否已含价")
    return lines


def format_preview(form, quote, calculated):
    """Use short lines in the same order as the JPG, without relying on fixed-width WeChat fonts."""
    group = calculated["group"]
    door = next(row for row in group["items"] if row.get("pricingRole") == "mainDoor")
    product = " ".join(str(v) for v in (form.get("material"), form.get("product_name") or form.get("zzcl")) if v)
    lines = [
        "【方案试算 · 不保存】" if calculated.get("simulation") else "【产品报价单 · 待确认】",
        f"客户名称：{quote['customerName']}",
        *calculated.get("changes", []),
        f"项目名称：{quote['projectName'] or '未填写'}",
        f"报价日期：{quote['quoteDate']}",
        "",
        "【品名与规格】",
        f"品名：{product or '未填写'}",
        f"门型：{form['door_type']}　开向：{door.get('openDirection') or '未填写'}",
    ]
    front, back = form.get("zmks"), form.get("fmks")
    if front and front == back:
        lines.append(f"正反面款式：{front}")
    else:
        lines.extend([f"正面款式：{front or '未填写'}", f"反面款式：{back or '未填写'}"])
    lines.extend([
        f"门框尺寸：{form['dw']} × {form['dh']} mm",
        f"计价尺寸：{door['width']} × {door['height']} mm",
        "",
        "【单樘明细】",
    ])
    if calculated.get("specified"):
        lines.append("只报门体和下列配件，每行配件按一套合计，不另收其他费用。" if len(group["items"]) > 1
                     else "只计门体，不另收其他费用。")
    for index, (row, detail) in enumerate(zip(group["items"], calculated["lines"], strict=True), 1):
        unit = "㎡" if row["unit"] in {"m2", "m²", "㎡"} else row["unit"]
        name = ("门体（门框面积）" if group["pricingMode"] == "framePlusTrim" else "门体（外围面积）") if row is door else row["productName"]
        lines.append(f"{index:02d}　{name}")
        if row is door and calculated.get("revised"):
            lines.append(row["productName"])
        if row is door and row.get("quantity") == 2 and door["width"] * door["height"] < 2000000:
            lines.append("不足 2 ㎡，按 2 ㎡起算")
        elif row is door and row.get("quantity") is not None:
            lines.append("按指定面积计价，图纸尺寸不变")
        rate = f"{row['unitPrice']} 元" + (f"/{unit}" if unit else "")
        lines.append(f"{detail['qty']} {unit} × {rate} = {detail['amount']} 元")
    lines.extend([
        "",
        f"单樘小计：{calculated['subtotal']} 元",
        f"订购数量：{group['doorQuantity']} 樘",
        f"报价合计：{calculated['total']} 元",
        "",
        quote["noticeText"],
        *("提醒：" + warning for warning in audit_items(form, group, specified=calculated.get("specified", False))),
    ])
    if calculated.get("simulation"):
        return "\n".join(lines)
    lines.extend([
        "仅修改报价，原图纸和已保存报价不变。确认后另存新版。" if calculated.get("revised") else "仅计以上明细，尚未保存。",
        "需要调整时，直接说明要改的行号或项目和新数值。",
        "",
        "请在 5 分钟内回复：",
        "“确认报价”保存并发送报价单图片",
        "“取消”放弃本次报价",
    ])
    return "\n".join(lines)


def jpeg(quote):
    with tempfile.TemporaryDirectory(prefix="wx-quote-") as temp:
        artifacts = render_quote_template_artifacts(quote, temp)
        data = Path(artifacts["jpg_path"]).read_bytes()
        if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9") or len(data) > 10 * 1024 * 1024:
            raise ValueError("Invalid quotation JPEG")
        return data


def linked_quote(task_id, customer):
    """Older versions discarded the chat receipt on switching. Only recover an unchanged, linked Weixin quote."""
    for match in quote_db.find_groups_by_task(task_id):
        saved = quote_db.get_by_id(match["quote_id"])
        if (saved and saved.get("weixinRequest") and not saved["weixinRequest"].startswith("erp:")
                and saved["customerName"] == customer
                and len(saved["doorGroups"]) == 1 and saved["doorGroups"][0]["taskId"] == task_id):
            return saved if saved["createdAt"] == saved["updatedAt"] else None
    return None


def saved_result(saved, action):
    if action != "info":
        return Result(f"报价单 {saved['id']} 已保存。", image=jpeg(saved), quote_id=saved["id"])
    group, = saved["doorGroups"]
    amounts = subprocess.run(["node", str(RULES)], input=json.dumps({"savedGroup": group}),
                             capture_output=True, encoding="utf8", check=True, timeout=10)
    total = json.loads(amounts.stdout)["total"]
    rate = next((item["unitPrice"] for item in group["items"] if item.get("pricingRole") == "mainDoor"), None)
    if not isinstance(rate, (float, int)):
        raise ValueError("Missing main door rate")
    rate = f"{rate:.2f}".rstrip("0").rstrip(".")
    return Result(f"{saved['customerName']} · {saved['quoteDate']} · 报价单 #{saved['id']}\n"
                  f"门体单价：{rate} 元/㎡，共 {group['doorQuantity']} 樘，报价合计：{total} 元。\n"
                  "可发“查看报价单”取回图片。")


async def prepare(action, previous, draft, review, app, source):
    if isinstance(previous, Resume) and not isinstance(action, Revision):
        return Result(EXPIRED)
    if isinstance(action, SpecifiedQuote) and action.question:
        return Result(action.question + "\n尚未生成新报价，原报价未改动。")
    if action == "cancel":
        return Result("已取消待确认的报价，未新增报价单。")
    if not draft:
        return Result("请先发当前单的客户、门型和尺寸，核对后再报价。")
    if action == "custom":
        return Result("微信目前按外围面积单价和 ERP 配件明细报价。其他计价方式请在 ERP 报价系统核对，未保存报价。")
    if action == "ask" and not draft.get("erpVersion"):
        return Result("门体每平方米报多少钱？直接回复单价即可，先试算，不保存。", needs_rate=True)
    try:
        if action == "confirm" and not previous:
            return Result(EXPIRED)
        if previous and action in {"confirm", "view", "info"}:
            if previous["quote_id"]:
                saved = await run_in_threadpool(quote_db.get_by_id, previous["quote_id"])
                if not saved or saved.get("weixinRequest") != previous["request_key"] or saved["updatedAt"] != previous["saved_at"]:
                    return Result("原报价已删除或修改，请在 ERP 报价历史中核对。")
                return await run_in_threadpool(saved_result, saved, action)
            if previous["expires"] <= time.time():
                return Result(EXPIRED)
            if previous["needs_edit"]:
                return Result("上次修改还未核对，请补充明细要求后再确认。\n" + HINT)
            if action in {"view", "info"}:
                return Result(previous["summary"])
            # Render exactly the reviewed snapshot. A failed export must not create a quote.
            return Result("", image=await run_in_threadpool(jpeg, json.loads(previous["payload"])))
        report = await run_in_threadpool(review, draft)
        if report.required:
            return Result("报价前还需要核对：\n" + report.required)
        task_id = draft.get("taskId", "")
        if draft.get("erpVersion") and action in {"ask", "view", "info"}:
            # The ERP form supplies the dimensions, not the original salesperson's price.
            form = report.form
            note = "" if action == "ask" else "本微信还没有可直接取回的报价单。"
            return Result(f"{form['dhdw']} · {form['door_type']} · {form['dw']} × {form['dh']} mm\n"
                          f"{note}门体每平方米报多少钱？直接回复单价即可，先试算，不保存。", needs_rate=True)
        if task_id and not draft.get("erpVersion"):
            explicit_date = any(f["key"] == "dhrq" for f in draft["fields"])
            if not await run_in_threadpool(app.weixin_task_matches, task_id, source, report.form, explicit_date):
                return Result(f"任务 {task_id} 已在网页处理、删除或与微信参数不一致，未报价。请在 ERP 核对原图纸。")
        if action in {"view", "info"}:
            saved = (await run_in_threadpool(linked_quote, task_id, report.form["dhdw"])
                     if task_id and not draft.get("erpVersion") else None)
            if not saved:
                return Result("这单没有可直接取回的微信报价单。门体每平方米报多少钱？", needs_rate=True)
            return await run_in_threadpool(saved_result, saved, action)
        result = await run_in_threadpool(preview, app, report.form, task_id, action, previous)
        if task_id and not isinstance(action, Revision):
            task = weixin_tasks.catalog().get(task_id)
            if task and task.get("quote_status") == "已报价":
                result.reply = "提醒：ERP 已标记这单报过价，确认将另存一份，请避免重复报价。\n" + result.reply
        return result
    except NeedRow as exc:
        if isinstance(previous, Resume):
            return Result(f"{exc}\n请指明项目和改动要求，或先续办上次报价。未改动明细。")
        return Result(str(exc), row_options=exc.options)
    except NeedDetail as exc:
        if isinstance(action, Revision) and action.semantic:
            return Result(f"{exc}\n原报价未改动。")
        rows = await run_in_threadpool(context, previous) if previous else None
        details = "\n".join(f"{i:02d}　{name}　{rate:g}元/{unit}" for i, name, unit, _, rate in rows["rows"]) if rows else ""
        return Result("\n".join(filter(None, [str(exc), details, HINT if rows else "", "本次没有保存或修改原报价。"])))
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError, HTTPException):
        logging.getLogger(__name__).exception("Weixin quote preparation failed")
        return Result("报价核算或图片生成失败，未新增报价单。请检查尺寸、门套和配件，或到 ERP 报价系统核对。")


def commit(con, draft_id, previous, action, result, now, app, source):
    """Called only inside the binding revision check, after slow template rendering."""
    if result.offer:
        offer = result.offer
        if source.startswith("erp:"):
            # Shared-task quotes can only be recovered through their own binding's receipt.
            offer["key"] = "erp:" + offer["key"]
        con.execute("INSERT OR REPLACE INTO quote_offers (draft_id, request_key, expires, payload, summary) "
                    "VALUES (?,?,?,?,?)", (draft_id, offer["key"], now + 300, json.dumps(offer["payload"]), result.reply))
    elif action == "confirm" and result.image and not previous["quote_id"]:
        if previous["expires"] <= now:
            return Result(EXPIRED)
        payload = json.loads(previous["payload"])
        try:
            saved = app.save_weixin_quote(payload, source, previous["request_key"])
        except (ValueError, OSError):
            logging.getLogger(__name__).exception("Weixin quote save failed")
            return Result("保存未完成，请核对 ERP 中的任务和报价历史。若图纸已在网页修改，请用网页报价。")
        # Numbered batch approvals carry their own snapshot instead of a current-draft offer.
        con.execute("INSERT OR REPLACE INTO quote_offers "
                    "(draft_id,request_key,expires,payload,summary,quote_id,saved_at) VALUES (?,?,?,?,?,?,?)",
                    (draft_id, previous["request_key"], previous["expires"], previous["payload"],
                     previous["summary"], saved["id"], saved["updatedAt"]))
        con.execute("INSERT OR IGNORE INTO quote_log SELECT ?, id, json_extract(content,'$.turn'), ?, ? "
                    "FROM drafts WHERE id=?", (previous["request_key"], saved["id"], saved["updatedAt"], draft_id))
        result.reply = f"报价单 {saved['id']} 已保存。可发“查看报价单”取回图片。"
        result.quote_id = saved["id"]
    elif isinstance(action, (Revision, SpecifiedQuote)):
        # Keep the editable snapshot, but do not let a subsequent 'confirm' approve stale amounts.
        con.execute("UPDATE quote_offers SET needs_edit=1 WHERE draft_id=? AND quote_id IS NULL", (draft_id,))
        if result.row_options and action.answer is None:
            deadline = now + 300 if previous["quote_id"] else min(now + 300, previous["expires"])
            details = {"edits": [e.model_dump(exclude_defaults=True) for e in action.edits], "options": result.row_options,
                       "semantic":action.semantic, "visible_rows":action.visible_rows, "prior":action.prior}
            con.execute("INSERT OR REPLACE INTO quote_questions VALUES (?,?,?,?,?,?)",
                        (draft_id, previous["request_key"], deadline, action.text, json.dumps(details), result.reply))
    elif action not in {"view", "confirm", "info"}:
        con.execute("DELETE FROM quote_offers WHERE draft_id=? AND quote_id IS NULL", (draft_id,))
    return result
