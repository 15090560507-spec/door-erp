"""Account-scoped ERP work shared by the two private assistant inboxes."""
import hashlib
import json
import time

import weixin_tasks as tasks
import weixin_work as work
from ai_routing import assistant_page
import weixin_quote


def attach(con, path):
    # Both local and shared changes participate in the same BEGIN IMMEDIATE.
    # Never attach the other inbox: it contains messages, images and approvals.
    con.execute("ATTACH DATABASE ? AS hub", (str(path),))
    con.executescript("""
        CREATE TABLE IF NOT EXISTS hub.checkpoints (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL, task TEXT NOT NULL,
            version TEXT NOT NULL, web INTEGER NOT NULL, updated INTEGER NOT NULL,
            selected INTEGER NOT NULL, state TEXT NOT NULL, UNIQUE(uid,task));
        CREATE INDEX IF NOT EXISTS hub.by_owner ON checkpoints(uid,seq);
        CREATE TABLE IF NOT EXISTS assistant_cursor (uid TEXT PRIMARY KEY, seen INTEGER NOT NULL);
    """)


def forget(con, uid):
    con.execute("DELETE FROM hub.checkpoints WHERE uid=?", (uid,))
    con.execute("DELETE FROM assistant_cursor WHERE uid=?", (uid,))


def publish(con, draft_id, *, select=False):
    row = con.execute("""SELECT d.* FROM drafts d JOIN bindings b
        ON d.uid=b.uid AND d.generation=b.generation WHERE d.id=?""", (draft_id,)).fetchone()
    if not row:
        return
    data = json.loads(row["content"])
    version = data.get("erpVersion") or data.get("linkedVersion")
    if not version or data.get("question") or not data.get("taskId"):
        return
    task = tasks.catalog().get(data["taskId"])
    if not task or tasks.version(task) != version:
        return
    uid, generation, turn = row["uid"], row["generation"], data["turn"]
    now = int(time.time())
    state = {}
    focus = con.execute("SELECT action FROM focus WHERE draft_id=?", (draft_id,)).fetchone()
    if focus:
        state["action"] = focus[0]
    # Only the reviewed single-order pricing inputs, not the conversation or
    # the expiring offer/request key. Resuming runs the calculator again.
    entry = con.execute("""SELECT updated,payload FROM agent_work
        WHERE generation=? AND draft_id=? AND turn=? AND version=? AND updated>?""",
                        (generation, draft_id, turn, version, now - work.RETENTION)).fetchone()
    if entry:
        if not entry["payload"]:
            state["rate"] = entry["updated"]
        else:
            quote = json.loads(entry["payload"])
            groups = quote["doorGroups"]
            if len(groups) == 1 and groups[0]["taskId"] == task["id"]:
                state["trial"] = [entry["updated"], {k: quote[k] for k in
                                  ("customerName", "quoteDate", "noticeText", "doorGroups")}]
    receipt = con.execute("""SELECT quote_id,saved_at,request_key FROM quote_log WHERE draft_id=? AND turn=?
        ORDER BY quote_id DESC LIMIT 1""", (draft_id, turn)).fetchone()
    if receipt:
        state["saved"] = [receipt[0], receipt[1], hashlib.sha256(receipt[2].encode()).hexdigest()]
    state["plans"] = [list(r) for r in con.execute("""SELECT variants,expires FROM agent_plans
        WHERE generation=? AND draft_id=? AND turn=? AND source=? AND expires>?
        ORDER BY rowid DESC LIMIT 3""", (generation, draft_id, turn, version, now))]
    state["outputs"] = [list(r) for r in con.execute("""SELECT kind,created FROM agent_outputs
        WHERE generation=? AND draft_id=? AND turn=? AND created>? ORDER BY rowid""",
        (generation, draft_id, turn, now - work.RETENTION))]
    if any(kind == "render" for kind, _ in state["outputs"]):
        effect = con.execute("SELECT task_id,back_id,display,started FROM effects WHERE draft_id=?",
                             (draft_id,)).fetchone()
        if effect:
            state["render"] = list(effect)
    if select:
        con.execute("UPDATE hub.checkpoints SET selected=0 WHERE uid=? AND selected=1", (uid,))
    else:
        # Completing a background delivery must not move focus to an older customer.
        select = bool(con.execute("SELECT 1 FROM hub.checkpoints WHERE uid=? AND task=? AND selected=1",
                                  (uid, task["id"])).fetchone())
    cur = con.execute("""INSERT OR REPLACE INTO hub.checkpoints(uid,task,version,web,updated,selected,state)
        VALUES (?,?,?,?,?,?,?)""", (uid, task["id"], version, bool(assistant_page.get()), now,
                                    int(select), json.dumps(state, ensure_ascii=False)))
    con.execute("INSERT OR REPLACE INTO assistant_cursor VALUES (?,?)", (uid, cur.lastrowid))


def restore(con, task, checkpoint, now, *, fresh):
    uid, generation = checkpoint["uid"], checkpoint["generation"]
    version = checkpoint["version"]
    row = con.execute("""SELECT * FROM drafts WHERE uid=? AND generation=?
        AND json_extract(content,'$.taskId')=? AND json_extract(content,'$.question')=''
        AND coalesce(json_extract(content,'$.erpVersion'),json_extract(content,'$.linkedVersion'))=?
        ORDER BY active DESC LIMIT 1""", (uid, generation, task["id"], version)).fetchone()
    if not row:
        row = tasks.open_task(con, uid, generation, task)
    draft_id, turn = row["id"], json.loads(row["content"])["turn"]
    key = (generation, draft_id, turn)
    state = json.loads(checkpoint["state"])
    # Never overlay new details on a locally approvable quote, render or patch.
    for table in ("quote_questions", "quote_offers", "agent_work", "agent_outputs", "agent_plans",
                  "order_revisions", "agent_slots", "agent_jobs", "swatches", "design_refs"):
        con.execute(f"DELETE FROM {table} WHERE draft_id=?", (draft_id,))
    con.execute("DELETE FROM paired_renders WHERE source_id=? OR target_id=?", (draft_id, draft_id))
    con.execute("UPDATE effects SET offer='',expires=0 WHERE draft_id=?", (draft_id,))
    if "trial" in state or "rate" in state:
        updated, quote = state.get("trial", (state.get("rate"), None))
        if updated > now - work.RETENTION:
            con.execute("INSERT INTO agent_work VALUES (?,?,?,?,?,?)",
                        (*key, updated, version, json.dumps(quote, ensure_ascii=False) if quote else None))
    if "saved" in state:
        qid, saved_at, request_hash = state["saved"]
        saved = weixin_quote.quote_db.get_by_id(qid)
        if (saved and saved.get("weixinRequest") and saved["updatedAt"] == saved_at
                and hashlib.sha256(saved["weixinRequest"].encode()).hexdigest() == request_hash
                and len(saved["doorGroups"]) == 1 and saved["doorGroups"][0]["taskId"] == task["id"]):
            con.execute("INSERT OR IGNORE INTO quote_log VALUES (?,?,?,?,?)",
                        (saved["weixinRequest"], draft_id, turn, qid, saved_at))
    for variants, expires in reversed(state["plans"]):
        if expires > now:
            con.execute("INSERT INTO agent_plans VALUES (?,?,?,?,?,?)", (*key, version, variants, expires))
    for kind, created in state["outputs"]:
        if created <= now - work.RETENTION:
            continue
        con.execute("INSERT INTO agent_outputs VALUES (?,?,?,?,?)", (*key, kind, created))
        if kind == "render" and "render" in state and not con.execute(
                "SELECT 1 FROM deliveries WHERE draft_id=?", (draft_id,)).fetchone():
            con.execute("""INSERT OR REPLACE INTO effects
                (draft_id,offer,expires,task_id,back_id,display,started) VALUES (?,'',0,?,?,?,?)""",
                        (draft_id, *state["render"]))
    con.execute("UPDATE drafts SET updated=? WHERE id=?", (checkpoint["updated"], draft_id))
    if not fresh and state.get("action"):
        con.execute("INSERT OR REPLACE INTO focus VALUES (?,?)", (draft_id, state["action"]))
    if not fresh and checkpoint["selected"]:
        active = con.execute("SELECT content FROM drafts WHERE generation=? AND active=1", (generation,)).fetchone()
        if active:
            local = json.loads(active[0])
            if not local.get("taskId") or local.get("question"):
                return  # Never displace an unfinished private intake.
        con.execute("UPDATE drafts SET active=(id=?) WHERE generation=?", (draft_id, generation))
        con.execute("UPDATE retired_drafts SET active=0 WHERE generation=?", (generation,))
        for table in ("agent_slots", "quote_choices", "paired_renders", "order_revisions"):
            con.execute(f"DELETE FROM {table} WHERE generation=?", (generation,))
        if state.get("rate", 0) + 3600 > now:
            con.execute("INSERT INTO agent_slots VALUES (?,?,?,?,?)", (*key, "unitPrice", state["rate"] + 3600))


def pull(con, uid=None, *, fresh=False):
    now = int(time.time())
    con.execute("DELETE FROM hub.checkpoints WHERE updated<=?", (now - work.RETENTION,))
    rows = con.execute("""SELECT b.generation,c.* FROM bindings b
        JOIN hub.checkpoints c ON c.uid=b.uid LEFT JOIN assistant_cursor s ON s.uid=b.uid
        WHERE (? OR (c.seq>coalesce(s.seen,0) AND c.web<>?)) AND (? IS NULL OR b.uid=?) ORDER BY c.seq""",
        (fresh, bool(assistant_page.get()), uid, uid)).fetchall()
    if not rows:
        return
    catalog = tasks.catalog()
    for row in rows:
        con.execute("INSERT OR REPLACE INTO assistant_cursor VALUES (?,?)", (row["uid"], row["seq"]))
        task = catalog.get(row["task"])
        if not task or tasks.version(task) != row["version"]:
            con.execute("DELETE FROM hub.checkpoints WHERE seq=?", (row["seq"],))
            continue
        restore(con, task, row, now, fresh=fresh)
        con.execute("UPDATE bindings SET revision=revision+1 WHERE generation=?", (row["generation"],))
