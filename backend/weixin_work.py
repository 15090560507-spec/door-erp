"""Per-order unfinished work. Never retain a chat, image, approval or request key here."""
import json
import time
from datetime import datetime

import weixin_tasks as tasks


RETENTION = 7 * 86400


def cleanup(con, now):
    con.execute("""DELETE FROM agent_outputs WHERE created<=? OR NOT EXISTS (
        SELECT 1 FROM drafts d JOIN bindings b ON b.generation=d.generation AND b.uid=d.uid
        WHERE d.generation=agent_outputs.generation AND d.id=agent_outputs.draft_id
        AND json_extract(d.content,'$.turn')=agent_outputs.turn)""", (now - RETENTION,))
    con.execute("""DELETE FROM agent_work WHERE updated<=? OR NOT EXISTS (
        SELECT 1 FROM drafts d JOIN bindings b ON b.generation=d.generation AND b.uid=d.uid
        WHERE d.generation=agent_work.generation AND d.id=agent_work.draft_id
        AND json_extract(d.content,'$.turn')=agent_work.turn)""", (now - RETENTION,))


def forget(con, draft_id):
    con.execute("DELETE FROM agent_work WHERE draft_id=?", (draft_id,))


def record(con, generation, draft_id, draft, result, action, now):
    if result.quote_id or action == "cancel":
        forget(con, draft_id)
    elif result.offer or result.needs_rate:
        if result.needs_rate and (entry := entries(con, generation).get(draft_id)) and entry["payload"]:
            # Asking again for a rate is not permission to discard previously edited accessories.
            return
        payload = json.dumps(result.offer["payload"], ensure_ascii=False) if result.offer else None
        task = tasks.catalog().get(draft["taskId"]) if draft.get("taskId") else None
        con.execute("INSERT OR REPLACE INTO agent_work VALUES (?,?,?,?,?,?)",
                    (generation, draft_id, draft["turn"], now, tasks.version(task) if task else "", payload))
    elif con.execute("SELECT 1 FROM quote_offers WHERE draft_id=? AND needs_edit=1", (draft_id,)).fetchone():
        # An unresolved correction must never be turned into a fresh approval for the old total.
        forget(con, draft_id)


def delivered_trial(con, generation, version):
    """An unmodified ERP estimate can seed a new edit, never a confirmation."""
    if not version.source or not version.trial or version.changes() or version.restored:
        return
    key = (generation, version.row_id, version.turn)
    row = con.execute("""SELECT content FROM drafts WHERE generation=? AND id=?
        AND json_extract(content,'$.turn')=?""", key).fetchone()
    if not row:
        return
    draft = json.loads(row["content"])
    task_id = draft.get("taskId")
    if not task_id or version.source != (draft.get("erpVersion") or draft.get("linkedVersion")):
        return
    # A simulation is not permission to discard an edited or already approved quote.
    if (con.execute("SELECT 1 FROM quote_offers WHERE draft_id=?", (version.row_id,)).fetchone()
            or con.execute("SELECT 1 FROM quote_log WHERE draft_id=? AND turn=?", key[1:]).fetchone()
            or con.execute("SELECT 1 FROM agent_work WHERE draft_id=? AND payload IS NOT NULL",
                           (version.row_id,)).fetchone()):
        return
    group, = version.trial["doorGroups"]
    trial = {**version.trial, "doorGroups": [{**group, "taskId": task_id}]}
    con.execute("INSERT OR REPLACE INTO agent_work VALUES (?,?,?,?,?,?)",
                (*key, int(time.time()), version.source, json.dumps(trial, ensure_ascii=False)))
    con.execute("DELETE FROM agent_slots WHERE generation=? AND draft_id=? AND slot='unitPrice'", key[:2])


def entries(con, generation):
    rows = con.execute("""SELECT w.*, d.content FROM agent_work w JOIN drafts d
        ON d.id=w.draft_id AND d.generation=w.generation
        WHERE w.generation=? AND w.turn=json_extract(d.content,'$.turn') AND w.updated>?
        ORDER BY w.updated DESC""", (generation, int(time.time()) - RETENTION,)).fetchall()
    catalog = tasks.catalog() if any(r["version"] for r in rows) else {}
    result = {}
    for row in rows:
        task_id = json.loads(row["content"]).get("taskId")
        if task_id and (task_id not in catalog or tasks.version(catalog[task_id]) != row["version"]):
            continue
        result[row["draft_id"]] = row
    return result


def day(row):
    return datetime.fromtimestamp(row["updated"], tasks.CHINA).date()


def stage(row):
    return "试算未保存" if row["payload"] else "待补门体单价"


def handoff(con, generation, draft_id, turn, kind):
    """Record what ERP returned, not a file, approval, prompt, or claim of Weixin delivery."""
    con.execute("INSERT OR REPLACE INTO agent_outputs VALUES (?,?,?,?,?)",
                (generation, draft_id, turn, kind, int(time.time())))


def returned_on(con, generation, kind, date):
    """Resolve a delivery day in the binding's own current versions, never by ERP creation time."""
    rows = con.execute("""SELECT o.draft_id, o.created FROM agent_outputs o
        JOIN drafts d ON o.draft_id=d.id AND o.generation=d.generation
        WHERE o.generation=? AND o.kind=? AND o.turn=json_extract(d.content,'$.turn') AND o.created>?""",
        (generation, kind, int(time.time()) - RETENTION))
    return {r["draft_id"] for r in rows if datetime.fromtimestamp(r["created"], tasks.CHINA).date() == date}


def progress(con, generation, row, *, unfinished=None):
    """Project one resolved order's live work, separately from its short chat history."""
    if not row or row["generation"] != generation:
        return {}
    draft = json.loads(row["content"])
    key = (generation, row["id"], draft["turn"])
    now = int(time.time())
    result = {"order": "ERP" if draft.get("taskId") else "草稿"}
    if draft.get("question"):
        result["needsFields"] = True
    outputs = con.execute("SELECT kind,created FROM agent_outputs WHERE generation=? AND draft_id=? "
                          "AND turn=? AND created>? ORDER BY rowid DESC", (*key, now - RETENTION))
    recent = [{"kind": r["kind"], "day": datetime.fromtimestamp(r["created"], tasks.CHINA).date().isoformat()}
              for r in outputs]
    if recent:
        result["returned"] = recent
    groups = con.execute("""SELECT json_array_length(variants) FROM agent_plans
        WHERE generation=? AND draft_id=? AND turn=? AND source=? AND expires>?
        ORDER BY rowid DESC LIMIT 3""", (*key, draft.get("erpVersion") or draft.get("linkedVersion") or "", now))
    if counts := [group[0] for group in groups]:
        result["planGroups"] = counts
    pending = [r[0] for r in con.execute("SELECT kind FROM agent_jobs WHERE generation=? AND draft_id=? "
                                         "AND turn=? AND expires>? ORDER BY rowid", (*key, now))]
    if pending:
        result["numbered"] = pending
    if con.execute("SELECT 1 FROM order_revisions WHERE generation=? AND draft_id=? AND expires>?",
                   (generation, row["id"], now)).fetchone():
        result["revision"] = "待核对，未写入"
    quote = con.execute("SELECT needs_edit FROM quote_offers WHERE draft_id=? AND quote_id IS NULL AND expires>?",
                        (row["id"], now)).fetchone()
    if quote:
        result["quote"] = "待补明细" if quote["needs_edit"] else "试算待确认"
    elif entry := (entries(con, generation) if unfinished is None else unfinished).get(row["id"]):
        result["quote"] = stage(entry)
    elif con.execute("SELECT 1 FROM quote_log WHERE draft_id=? AND turn=?", key[1:]).fetchone():
        result["quote"] = "有保存记录，取用前需核对"
    effect = con.execute("SELECT offer<>'' AND expires>? AS awaiting, task_id<>'' OR back_id<>'' AS requested "
                         "FROM effects WHERE draft_id=?", (now, row["id"])).fetchone()
    if effect and effect["awaiting"]:
        result["render"] = "方案待确认"
    elif con.execute("SELECT 1 FROM deliveries WHERE draft_id=? AND expires>?", (row["id"], now)).fetchone():
        result["render"] = "等待取图"
    elif effect and effect["requested"]:
        result["render"] = "有渲染请求，结果需核对"
    return result


def context(work, active_id):
    # Even a list of customer names is unnecessary for deciding whether to resume.
    current = work.get(active_id)
    return {"count": len(work), "current": stage(current) if current else ""}


def listing(rows):
    if not rows:
        return "近 7 天没有可续办的报价。已保存的报价可按客户查询。"
    lines = [f"未完成报价 · {len(rows)} 单"]
    for row in list(rows)[:8]:
        draft = json.loads(row["content"])
        values = {f["key"]: f["value"] for f in draft["fields"]}
        ref = draft.get("taskId") or row["draft_id"][:8]
        lines.append(f"{day(row):%m-%d} · {values.get('dhdw') or '未命名'} · "
                     f"{values.get('door_type') or '门型待补'} #{ref} · {stage(row)}")
    if len(rows) > 8:
        lines.append("仅列最近 8 单。")
    return "\n".join(lines)
