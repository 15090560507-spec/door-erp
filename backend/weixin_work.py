"""Per-order unfinished work. Never retain a chat, image, approval or request key here."""
import json
import time
from datetime import datetime

import weixin_tasks as tasks


RETENTION = 7 * 86400


def cleanup(con, now):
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
