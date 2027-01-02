"""Weixin drawing proposals. A model may propose changes, never approve them."""
import json
import re
import secrets
import time

from fastapi import HTTPException, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

import weixin_tasks as tasks
import assistant_memory
from door_intake import DIMENSIONS, FIELDS
from models import CADRequest
from workshop_notes import automatic_notes


EXPIRED = "没有有效的原单修改请求，可能已过期、已切单或原单有变化。请重新核对，本次未修改。"
LABELS = {
    **FIELDS, "fw_left_str": "左框截面", "fw_right_str": "右框截面", "fw_top_str": "上框截面",
    "th_str": "下槛截面", "threshold_type": "下槛方案", "panel_preset": "固定款式",
    "use_light_size": "使用见光尺寸", "has_dj": "吊脚", "dj_height": "吊脚高度",
    "has_outer_portal": "外门头门柱", "has_outer_portal2": "外门头门柱2", "has_outer_landscape": "一门一景",
    "trim_manual_fields": "手动压框项", "trim_auto_fields": "自动压框项",
}


def notes(form):
    manual = str(form.get("sm") or "").strip()
    try:
        lines = automatic_notes(CADRequest(**form))
        automatic = "；".join(lines) or "无"
    except ValidationError:
        automatic = "请在 ERP 核对图纸参数"
    return f"车间生产批注（手填）：{manual or '未填写'}\n图纸自动批注：{automatic}"


def note_value(field, existing):
    value = field["value"]
    if field.get("mode") == "clear" or value == "无":
        return ""
    if not existing or field.get("mode") == "replace":
        return value
    return existing if value in existing.splitlines() else existing + "\n" + value


def display(value):
    if isinstance(value, list):
        return "、".join(LABELS.get(k, k) for k in value) or "无"
    if isinstance(value, bool):
        return "是" if value else "否"
    return "空" if value in ("", None) else str(value)


def propose(app, draft, result, prior, review):
    task = tasks.catalog().get(draft["taskId"])
    live_version = draft.get("erpVersion") or draft.get("linkedVersion")
    if not task or tasks.version(task) != live_version:
        return None, EXPIRED
    if blocked := tasks.edit_block(task):
        return None, blocked
    if result.get("questions"):
        return None, "原单未修改，请核对：\n" + "\n".join(result["questions"])
    original = task["params"]
    expected = tasks.edit_version(task)
    base = dict(original)
    if prior:
        if prior["version"] != expected or prior["expires"] <= time.time():
            return None, EXPIRED
        base.update(json.loads(prior["patch"]))
    updates = []
    for field in result["fields"]:
        if field["key"] == "dhdw":
            if field["value"] != original.get("dhdw"):
                return None, "客户与当前原单不一致，这条暂未合并。请先选定要改的订单，另开请发「新单」。"
            continue
        if field["key"] == "sm":
            field = {**field, "value": note_value(field, base.get("sm"))}
        updates.append(field)
    if not updates:
        return None, "原单未修改。请说明想调整哪一项。"
    report = review(updates, [], base=base)
    if report.required:
        return None, "原单未修改。\n" + report.required
    form = report.form
    patch = {k: v for k, v in form.items() if v != original.get(k)}
    if not patch:
        return None, "核对后与 ERP 原单相同，无需修改。"
    try:
        app.validate_weixin_revision(form)
        CADRequest(**form)
    except (HTTPException, ValidationError) as exc:
        return None, "原单未修改。请核对：" + (str(exc.detail) if isinstance(exc, HTTPException) else "图纸参数格式。")
    changes = [f"{LABELS.get(k, k)}：{display(original.get(k))} → {display(v)}"
               + (" mm" if k in DIMENSIONS or k.startswith("overlap_") else "") for k, v in patch.items()]
    code = f"{secrets.randbelow(1000000):06d}"
    if prior and code == prior["code"]:
        code = f"{(int(code) + 1) % 1000000:06d}"
    lines = ["【修改 ERP 原单 · 待确认】", tasks.label(task), *changes, notes(form),
             "以上是修改预览，原单尚未改动。确认后将更新原单并记录修改人、时间和前后值。"]
    if task.get("quote_status") == "已报价":
        lines.append("此单已有报价，历史报价不会同步改动，请另行核价。")
    lines += ["看图请发「预览修改稿」，放弃请发「取消修改」。",
              "请在 5 分钟内单独回复以下内容才会修改原单：", f"确认修改原单 {code}"]
    reply = "\n".join(lines)
    if len(reply) > 1800:
        return None, "变更内容太长，微信无法完整展示，请在 ERP 核对。未修改原单。"
    return (task["id"], expected, json.dumps(patch, ensure_ascii=False), code), reply


def pending(con, generation):
    return con.execute("SELECT * FROM order_revisions WHERE generation=?", (generation,)).fetchone()


def live(row):
    if row and row["expires"] > time.time():
        task = tasks.catalog().get(row["task_id"])
        if task and tasks.edit_version(task) == row["version"] and not tasks.edit_block(task):
            return task
    return None


async def control(db, body, app, check_user, *, expected=None):
    """Handle approvals outside model routing, binding them to one peer, draft, and live version."""
    command = body.text
    explicit = command.startswith("确认修改原单") or command in {"预览修改稿", "取消修改"}
    if not explicit and command not in {"确认", "取消"}:
        return None
    with db() as con:
        binding = con.execute("SELECT * FROM bindings WHERE peer=?", (body.peer,)).fetchone()
        if expected is not None and binding != expected:
            raise HTTPException(409, "订单进度已变，请重新核对修改内容。")
        if not binding:
            return None
        uid, generation = binding["uid"], binding["generation"]
        check_user(uid)
        receipt = con.execute("SELECT reply FROM receipts WHERE generation=? AND mid=?", (generation, body.mid)).fetchone()
        if receipt:
            return {"reply": receipt["reply"]}
        row = pending(con, generation)
        if not explicit and not row:
            return None
        task = live(row)
        consume = not task
        if not task:
            reply = EXPIRED
        elif body.images or body.quoted:
            reply = "请单独发送文字指令，不能引用或附图确认。原单未修改。"
        elif command in {"取消修改", "取消"}:
            consume = True
            reply = "已取消修改，ERP 原单未变。"
        elif command == "预览修改稿":
            reply = None
            form = {**task["params"], **json.loads(row["patch"])}
        elif not re.fullmatch(r"确认修改原单\s+" + row["code"], command):
            reply = "未修改原单。请核对上一条变更明细，按提示完整回复「确认修改原单 六位码」，或发「取消修改」。"
        else:
            consume = True
            try:
                app.confirm_weixin_revision(task["id"], row["version"], json.loads(row["patch"]), uid)
            except (HTTPException, ValueError):
                reply = EXPIRED
            else:
                tasks.reconcile(con)
                con.execute("UPDATE drafts SET updated=? WHERE id=?", (int(time.time()), row["draft_id"]))
                assistant_memory.publish(con, row["draft_id"], select=True)
                reply = f"已修改 ERP 原单 #{task['id']}（{task['customer']}），修改记录已保存。可发「查看草稿」核对。"
        if consume:
            con.execute("DELETE FROM order_revisions WHERE generation=?", (generation,))
            con.execute("UPDATE bindings SET revision=revision+1 WHERE generation=?", (generation,))
        if reply:
            con.execute("INSERT INTO receipts VALUES (?,?,?,?)", (generation, body.mid, int(time.time()), reply))
            return {"reply": reply}
    try:
        sheet = await run_in_threadpool(app.render_weixin_sheet, form)
    except Exception:
        return {"reply": "预览生成失败，请核对图纸参数。原单未修改。"}
    with db() as con:
        check_user(uid)
        current = pending(con, generation)
        if not live(current) or current != row:
            return {"reply": EXPIRED}
    return Response(sheet, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
