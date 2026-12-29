"""Live ERP task links for Weixin. Never expose another binding's intake history."""
import hashlib
import json
import re
import secrets
import time
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from fastapi import HTTPException

from config import TASKS_DB_FILE
from door_intake import FIELDS

CHINA = timezone(timedelta(hours=8))


def local_day(value):
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return moment.astimezone(CHINA).date() if moment.tzinfo else moment.date()
    except (ValueError, OverflowError):
        return None


@lru_cache(maxsize=1)
def _read(path, stamp):
    # The task store atomically replaces the JSON file. Do not keep photos or history in memory.
    with path.open(encoding="utf-8") as stream:
        rows = json.load(stream)
    if not isinstance(rows, list) or any(not isinstance(t, dict) or not t.get("id") for t in rows):
        raise ValueError("Invalid drawing task database")
    keys = ("id", "customer", "project", "door_type", "size", "status", "params", "date",
            "created_at", "approved_at", "weixin_account", "weixin_locked", "quote_status", "confirm_status")
    tasks = {t["id"]: {**{k: t.get(k) for k in keys}, "edit_count": len(t.get("history") or [])} for t in rows}
    if len(tasks) != len(rows):
        raise ValueError("Duplicate drawing task id")
    return tasks


def catalog():
    try:
        path = Path(TASKS_DB_FILE)
        stat = path.stat()
        return _read(path, (stat.st_ino, stat.st_mtime_ns, stat.st_size))
    except (OSError, ValueError, TypeError):
        raise HTTPException(503, "ERP 绘图任务暂时无法读取，本次未操作。请稍后重试。") from None


def version(task):
    payload = json.dumps([task["id"], task.get("created_at"), task.get("params")],
                         ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def edit_version(task):
    count = len(task.get("history") or []) if "history" in task else task.get("edit_count", 0)
    keys = ("customer", "project", "door_type", "size", "date", "status", "quote_status", "confirm_status")
    return json.dumps([version(task), count, *(task.get(k) for k in keys)])


def edit_block(task):
    if task["status"] not in {"待绘制", "待修改"} or task.get("confirm_status") == "已确认":
        return "这单已进入审核或确认流程，微信不能覆盖原单，本次未修改。请在 ERP 核对。"
    return ""


def snapshot(task, turn=1):
    # Only form fields are visible to the intake model. CAD needs the complete live form, not this projection.
    params = task.get("params") or {}
    fields = [{"key": key, "label": label, "value": params[key], "turn": turn}
              for key, label in FIELDS.items() if isinstance(params.get(key), (str, int, float))
              and params[key] != ""]
    return {"taskId": task["id"], "erpVersion": version(task), "fields": fields,
            "turn": turn, "question": "", "questions": [], "text": "",
            "syncNote": f"{task['status']} · 读取 ERP 原单，不修改图纸。"}


def live_form(draft):
    task = catalog().get(draft["taskId"])
    if not task or version(task) != draft["erpVersion"]:
        raise HTTPException(409, "ERP 任务已修改或删除，请重新查看后操作。")
    return deepcopy(task["params"] or {})


def open_task(con, uid, generation, task):
    # A private conversation cursor. Never join a colleague's actual draft.
    row = con.execute("SELECT * FROM drafts WHERE uid=? AND generation=? "
                      "AND json_extract(content,'$.taskId')=? AND json_extract(content,'$.erpVersion') IS NOT NULL",
                      (uid, generation, task["id"])).fetchone()
    if row:
        return row
    key = secrets.token_hex(12)
    con.execute("INSERT INTO drafts VALUES (?,?,?,0,?,?)",
                (key, uid, generation, int(time.time()), json.dumps(snapshot(task), ensure_ascii=False)))
    return con.execute("SELECT * FROM drafts WHERE id=?", (key,)).fetchone()


def unique(rows):
    """One selection per drawing even if its author also opened the shared ERP view."""
    picked = {}
    for row in rows:
        data = json.loads(row["content"])
        key = data.get("taskId") or row["id"]
        if key not in picked or row["active"]:
            picked[key] = row
    return list(picked.values())


def label(task):
    params = task["params"] or {}
    parts = [params.get("dhdw") or task["customer"], task["door_type"], task["size"], task["status"],
             params.get("ddh"), task["project"], task["date"], task["weixin_account"]]
    return f"ERP #{task['id']} " + " · ".join(str(s) for s in parts if s)


def listing(tasks, page=1, heading="ERP 绘图任务"):
    start = (page - 1) * 8
    visible = tasks[start:start + 8]
    if not visible:
        return "本页没有 ERP 绘图任务。"
    lines = [f"{heading}（共 {len(tasks)} 份）", *(label(t) for t in visible)]
    lines.append(f"查看或操作请发“ERP #{visible[0]['id']}”或“ERP #{visible[0]['id']} 生成线稿”。")
    if len(tasks) > start + 8 and heading == "ERP 绘图任务":
        lines.append(f"下一页：ERP任务{page + 1}")
    return "\n".join(lines)


def find(target, *, partial=False):
    key = target.lstrip("#").removesuffix("的").casefold()
    tasks = catalog()
    if key in tasks:
        return [tasks[key]]
    if not key or target.startswith("#"):
        return []
    exact, shorter, fuzzy = [], [], []
    for task in tasks.values():
        p = task["params"] or {}
        name, kind, project, number = (re.sub(r"\s+", "", str(s or "")).casefold() for s in
                                       (p.get("dhdw") or task["customer"], task["door_type"],
                                        p.get("gdmc") or task["project"], p.get("ddh")))
        if key in {name, number, project, name + kind, name + "的" + kind}:
            exact.append(task)
        elif len(key) >= 2 and name.endswith(key):
            shorter.append(task)
        elif partial and any(key in s for s in (name, project, number)):
            fuzzy.append(task)
    return exact or shorter or fuzzy


def retire(con, row):
    """Keep the private snapshot out of all selectors until its original retention deadline."""
    con.execute("INSERT INTO retired_drafts SELECT * FROM drafts WHERE id=?", (row["id"],))
    con.execute("UPDATE bindings SET revision=revision+1 WHERE generation=?", (row["generation"],))
    con.execute("DELETE FROM quote_choices WHERE generation=?", (row["generation"],))
    con.execute("DELETE FROM drafts WHERE id=?", (row["id"],))


def reconcile(con):
    linked = con.execute("""
        SELECT id, generation, json_extract(content,'$.taskId') AS task_id,
               json_extract(content,'$.erpVersion') AS erp, json_extract(content,'$.linkedVersion') AS original,
               json_extract(content,'$.turn') AS turn, json_extract(content,'$.syncNote') AS note
        FROM drafts WHERE json_extract(content,'$.taskId') != ''
    """).fetchall()
    if not linked:
        return
    tasks = catalog()
    for row in linked:
        task = tasks.get(row["task_id"])
        if not task:
            retire(con, row)
            continue
        # A web edit supersedes the old Weixin parameters. A status change alone is not a new form.
        if not row["erp"] and (not task["weixin_locked"] or row["original"] == version(task)):
            continue
        changed = version(task) != row["erp"]
        if changed:
            # No approval, pending image or late response may cross a change to the form.
            con.execute("DELETE FROM agent_turns WHERE generation=? AND scope=?", (row["generation"], row["id"]))
            for table in ("effects", "deliveries", "swatches", "design_refs", "quote_offers"):
                con.execute(f"DELETE FROM {table} WHERE draft_id=?", (row["id"],))
            con.execute("UPDATE bindings SET revision=revision+1 WHERE generation=?", (row["generation"],))
            con.execute("DELETE FROM quote_choices WHERE generation=?", (row["generation"],))
        if changed or not (row["note"] or "").startswith(str(task["status"])):
            fresh = snapshot(task, row["turn"] + int(changed))
            if row["original"] or not row["erp"]:
                fresh["linkedVersion"] = fresh["erpVersion"]
                fresh["text"] = con.execute("SELECT json_extract(content,'$.text') FROM drafts WHERE id=?",
                                            (row["id"],)).fetchone()[0] or ""
            con.execute("UPDATE drafts SET content=? WHERE id=?", (json.dumps(fresh, ensure_ascii=False), row["id"]))
