"""Weixin intake: share validated order parameters, never chat transcripts or review submissions."""
import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import subprocess
import time
from contextlib import asynccontextmanager, closing, contextmanager
from pathlib import Path
from typing import NamedTuple
from weakref import WeakValueDictionary

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from auth import ENTRY_ROLES, require_roles, user_db
from ai_routing import assistant_page
from config import DATA_DIR
from door_intake import CLARIFICATIONS, FIELDS, Intake, extract_fields, validated_jpeg, weixin_chat
import weixin_agent
import weixin_cad as cad
from erp_agent import ToolError
import weixin_brain as brain
import weixin_workspace as workspace
import weixin_work as work
import weixin_design
import weixin_effect
import weixin_orders
import weixin_tasks
import weixin_revision as revision
import weixin_review
import weixin_quote
import weixin_quote_edit
import assistant_memory as shared

router = APIRouter(prefix="/api/door-intake/weixin")
entry = require_roles(*ENTRY_ROLES)
DATABASE = Path(DATA_DIR) / "weixin_intake.db"
WEB_DATABASE = Path(DATA_DIR) / "assistant.db"
RULES = Path(__file__).with_name("review_intake.cjs")
RETENTION = 30 * 86400
ERP_HOME = os.getenv("WEIXIN_ERP_URL", "https://124.223.87.161/").strip().rstrip("/") + "/"
MENU = (
    f"西州 ERP\n{ERP_HOME}\n"
    f"图纸录入\n{ERP_HOME}?wx=entry\n"
    f"微信草稿\n{ERP_HOME}?wx=drafts\n"
    f"效果渲染\n{ERP_HOME}?wx=render\n"
    f"报价系统\n{ERP_HOME}?wx=quote"
)
_peer_locks = WeakValueDictionary()


@asynccontextmanager
async def peer_slot(peer, *, polling=False):
    # Keep a strong reference while waiting or processing, not after the queue drains.
    lock = _peer_locks.setdefault(peer, asyncio.Lock())
    queued = time.monotonic()
    async with lock:
        started = time.monotonic()
        token = brain.run_id.set(secrets.token_hex(5))
        try:
            yield
        finally:
            run = brain.run_id.get()
            brain.run_id.reset(token)
            if not polling:
                brain.timing.info("weixin.agent stage=message run=%s queue_ms=%d processing_ms=%d",
                                  run, (started - queued) * 1000, (time.monotonic() - started) * 1000)


def enabled():
    return len(os.getenv("WEIXIN_INTAKE_TOKEN", "")) >= 32


def gateway(authorization: str = Header("")):
    if not enabled():
        raise HTTPException(404, "未启用微信接单")
    expected = "Bearer " + os.environ["WEIXIN_INTAKE_TOKEN"]
    if not secrets.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(401, "微信接单凭据无效")


@contextmanager
def db():
    # Both channels use the same tools, but never the same private working set.
    con = sqlite3.connect(WEB_DATABASE if assistant_page.get() else DATABASE)
    con.row_factory = sqlite3.Row
    try:
        with con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS codes (uid TEXT PRIMARY KEY, digest TEXT UNIQUE, expires INTEGER);
                CREATE TABLE IF NOT EXISTS bindings (peer TEXT PRIMARY KEY, uid TEXT UNIQUE, generation TEXT, revision INTEGER);
                CREATE TABLE IF NOT EXISTS drafts (id TEXT PRIMARY KEY, uid TEXT, generation TEXT, active INTEGER,
                    updated INTEGER, content TEXT);
                CREATE INDEX IF NOT EXISTS inbox ON drafts(uid,updated);
                CREATE TABLE IF NOT EXISTS retired_drafts AS SELECT * FROM drafts WHERE 0;
                CREATE TABLE IF NOT EXISTS focus (draft_id TEXT PRIMARY KEY, action TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS order_revisions (
                    generation TEXT PRIMARY KEY, draft_id TEXT, task_id TEXT, version TEXT,
                    patch TEXT, code TEXT, expires INTEGER);
                CREATE TABLE IF NOT EXISTS agent_turns (generation TEXT, scope TEXT, created INTEGER,
                    question TEXT, answer TEXT);
                CREATE INDEX IF NOT EXISTS turn_scope ON agent_turns(generation,scope);
                CREATE TABLE IF NOT EXISTS agent_results (generation TEXT PRIMARY KEY, query TEXT,
                    picks TEXT, expires INTEGER);
                CREATE TABLE IF NOT EXISTS agent_slots (generation TEXT PRIMARY KEY, draft_id TEXT, turn INTEGER,
                    slot TEXT, expires INTEGER);
                CREATE TABLE IF NOT EXISTS agent_work (generation TEXT, draft_id TEXT PRIMARY KEY, turn INTEGER,
                    updated INTEGER, version TEXT NOT NULL, payload TEXT);
                CREATE INDEX IF NOT EXISTS work_owner ON agent_work(generation,updated);
                CREATE TABLE IF NOT EXISTS agent_outputs (generation TEXT, draft_id TEXT, turn INTEGER,
                    kind TEXT, created INTEGER, PRIMARY KEY(generation,draft_id,kind));
                CREATE TABLE IF NOT EXISTS cad_links (id TEXT PRIMARY KEY, generation TEXT, draft_id TEXT,
                    turn INTEGER, source TEXT, changes TEXT, expires INTEGER);
                CREATE INDEX IF NOT EXISTS cad_owner ON cad_links(generation,draft_id);
                CREATE TABLE IF NOT EXISTS agent_plans (generation TEXT, draft_id TEXT, turn INTEGER,
                    source TEXT, variants TEXT, expires INTEGER);
                CREATE INDEX IF NOT EXISTS plan_owner ON agent_plans(generation,draft_id);
                CREATE TABLE IF NOT EXISTS agent_jobs (generation TEXT, code TEXT, draft_id TEXT, turn INTEGER,
                    kind TEXT, payload TEXT, expires INTEGER, PRIMARY KEY(generation,code));
                CREATE TABLE IF NOT EXISTS swatches (draft_id TEXT PRIMARY KEY, mode TEXT NOT NULL,
                    image BLOB, expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS design_refs (draft_id TEXT PRIMARY KEY, payload TEXT NOT NULL,
                    expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS effects (draft_id TEXT PRIMARY KEY, offer TEXT, expires INTEGER,
                    task_id TEXT, started INTEGER);
                CREATE TABLE IF NOT EXISTS quote_offers (draft_id TEXT PRIMARY KEY, request_key TEXT,
                    expires INTEGER, payload TEXT, summary TEXT, quote_id INTEGER, saved_at TEXT);
                CREATE TABLE IF NOT EXISTS quote_choices (generation TEXT PRIMARY KEY, command TEXT,
                    current_id TEXT, expires INTEGER);
                CREATE TABLE IF NOT EXISTS quote_questions (draft_id TEXT PRIMARY KEY, request_key TEXT,
                    expires INTEGER, command TEXT, details TEXT, reply TEXT);
                CREATE TABLE IF NOT EXISTS paired_renders (generation TEXT PRIMARY KEY, source_id TEXT,
                    target_id TEXT, turn INTEGER, offer TEXT, expires INTEGER);
                CREATE TABLE IF NOT EXISTS deliveries (ticket TEXT PRIMARY KEY, draft_id TEXT, display TEXT,
                    task_id TEXT, back_id TEXT, expires INTEGER, UNIQUE(draft_id, display));
                CREATE TABLE IF NOT EXISTS receipts (generation TEXT, mid TEXT, created INTEGER, reply TEXT,
                    PRIMARY KEY(generation,mid));
            """)
            shared.attach(con, Path(DATABASE).with_name("assistant_work.db"))
            con.execute("BEGIN IMMEDIATE")
            # Existing task_id values are front previews; keep them usable after upgrade.
            columns = {row["name"] for row in con.execute("PRAGMA table_info(effects)")}
            if "back_id" not in columns:
                con.execute("ALTER TABLE effects ADD COLUMN back_id TEXT NOT NULL DEFAULT ''")
            if "display" not in columns:
                con.execute("ALTER TABLE effects ADD COLUMN display TEXT NOT NULL DEFAULT 'preview'")
            if "needs_edit" not in {row["name"] for row in con.execute("PRAGMA table_info(quote_offers)")}:
                con.execute("ALTER TABLE quote_offers ADD COLUMN needs_edit INTEGER NOT NULL DEFAULT 0")
            if "numbered" not in {row["name"] for row in con.execute("PRAGMA table_info(deliveries)")}:
                con.execute("ALTER TABLE deliveries ADD COLUMN numbered INTEGER NOT NULL DEFAULT 0")
            cutoff = int(time.time()) - RETENTION
            con.execute("DELETE FROM drafts WHERE updated < ?", (cutoff,))
            con.execute("DELETE FROM retired_drafts WHERE updated < ?", (cutoff,))
            weixin_tasks.reconcile(con)
            weixin_quote.init_log(con)
            if brain.enabled():
                shared.pull(con)
            cad.cleanup(con, int(time.time()))
            con.execute("DELETE FROM order_revisions WHERE expires<=? OR NOT EXISTS "
                        "(SELECT 1 FROM drafts d JOIN bindings b ON d.generation=b.generation AND d.uid=b.uid "
                        "WHERE d.id=order_revisions.draft_id AND d.active=1 AND b.generation=order_revisions.generation "
                        "AND json_extract(d.content,'$.taskId')=order_revisions.task_id)", (int(time.time()),))
            brain.cleanup(con)
            con.execute("DELETE FROM paired_renders WHERE expires<=? OR generation NOT IN (SELECT generation FROM bindings) "
                        "OR source_id NOT IN (SELECT id FROM drafts WHERE active=1) OR NOT EXISTS "
                        "(SELECT 1 FROM drafts WHERE id=target_id AND json_extract(content,'$.turn')=paired_renders.turn)",
                        (int(time.time()),))
            con.execute("DELETE FROM focus WHERE draft_id NOT IN (SELECT id FROM drafts)")
            con.execute("DELETE FROM swatches WHERE expires<=? OR draft_id NOT IN (SELECT id FROM drafts WHERE active=1)",
                        (int(time.time()),))
            con.execute("DELETE FROM design_refs WHERE expires<=? OR draft_id NOT IN (SELECT id FROM drafts WHERE active=1)",
                        (int(time.time()),))
            con.execute("DELETE FROM quote_questions WHERE expires<=? OR draft_id NOT IN "
                        "(SELECT id FROM drafts WHERE active=1 AND generation IN (SELECT generation FROM bindings))",
                        (int(time.time()),))
            con.execute("DELETE FROM quote_choices WHERE expires<=? OR generation NOT IN (SELECT generation FROM bindings)",
                        (int(time.time()),))
            # Keep completed work when switching customers, never an approval or a pending delivery.
            con.execute("DELETE FROM effects WHERE draft_id NOT IN (SELECT id FROM drafts)")
            con.execute("UPDATE effects SET offer='', expires=0 WHERE offer<>'' AND draft_id IN "
                        "(SELECT id FROM drafts WHERE active=0)")
            con.execute("DELETE FROM quote_offers WHERE draft_id NOT IN (SELECT id FROM drafts) OR "
                        "(quote_id IS NULL AND draft_id IN (SELECT id FROM drafts WHERE active=0))")
            con.execute("DELETE FROM deliveries WHERE expires <= ? OR draft_id NOT IN "
                        "(SELECT id FROM drafts JOIN effects ON id=draft_id WHERE active=1 OR deliveries.numbered=1)",
                        (int(time.time()),))
            con.execute("DELETE FROM receipts WHERE created < ?", (cutoff,))
            con.execute("DELETE FROM codes WHERE expires <= ?", (int(time.time()),))
            yield con
    finally:
        con.close()


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def check_user(uid):
    user = user_db.load_all_users().get(uid, {})
    if user.get("role") not in ENTRY_ROLES:
        raise HTTPException(403, "绑定账号没有录入权限")
    return account_label(uid, user)


@router.get("/cad/{key}/{kind}")
def cad_delivery(key: str, kind: str, request: Request, user=Depends(entry)):
    if kind not in {"details", "preview", "dxf"} or not re.fullmatch("[0-9a-f]{32}", key):
        raise HTTPException(404, "无效图纸链接。")
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    try:
        result = cad.fetch(db, user["uid"], key, review_order, request.app.state.drawing_executor, kind)
    except HTTPException:
        raise
    except Exception:
        logging.getLogger(__name__).exception("Weixin CAD renderer failed")
        raise HTTPException(503, "图纸暂时无法生成，请在 ERP 核对参数。") from None
    if kind == "details":
        return Response(json.dumps(result, ensure_ascii=False), media_type="application/json", headers=headers)
    if kind == "preview":
        return Response(result, media_type="image/jpeg", headers=headers)
    headers["Content-Disposition"] = 'attachment; filename="drawing.dxf"'
    return Response(result, media_type="application/octet-stream", headers=headers)


def account_label(uid, user):
    name = user.get("name")
    return f"{name}（{uid}）" if name and name != uid else uid


def task_source(uid, draft_id):
    # The shared task must not carry a private draft link or the chat transcript.
    return digest(f"{uid}:{draft_id}")


def legacy_task_accounts(tasks):
    """Resolve old links in one read, without opening an intake write transaction."""
    missing = {t["id"]: t["weixin_source"] for t in tasks
               if t.get("from_weixin") and t.get("weixin_source") and not t.get("weixin_account")}
    if not missing or not DATABASE.is_file():
        return {}
    try:
        with closing(sqlite3.connect(DATABASE.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.5)) as con:
            rows = con.execute("SELECT id,uid,json_extract(content,'$.taskId') FROM drafts WHERE updated>=?",
                               (int(time.time()) - RETENTION,)).fetchall()
    except sqlite3.Error:
        logging.getLogger(__name__).warning("微信草稿暂不可用，旧任务仅显示编号")
        return {}
    owners = {tid: uid for draft_id, uid, tid in rows
              if tid in missing and missing[tid] == task_source(uid, draft_id)}
    users = user_db.load_all_users() if owners else {}
    return {tid: account_label(uid, users.get(uid, {})) for tid, uid in owners.items()}


def save_from_web(uid, source, task, tasks):
    # Serialize manual imports with printing, including a form left open in a second tab.
    with db() as con:
        row = con.execute("SELECT * FROM drafts WHERE uid=? AND id=?", (uid, source.id)).fetchone()
        if not row:
            raise HTTPException(404, "当前账号找不到这份微信草稿，请核对账号和有效期。")
        draft = json.loads(row["content"])
        if draft.get("taskId"):
            raise HTTPException(409, f"这份微信草稿已关联任务 {draft['taskId']}，请打开原任务核对。")
        if draft["turn"] != source.turn:
            raise HTTPException(409, "微信草稿已有新修改，请重新载入核对。")
        task["weixin_account"] = check_user(uid)
        task_id, warning = tasks.save_weixin_task(task, task_source(uid, source.id), "")
        if warning:
            raise HTTPException(409, f"{warning}（{task_id}）")
        draft.update(taskId=task_id, linkedVersion=weixin_tasks.version(task),
                     syncNote="已在网页保存，后续修改请在 ERP 核对。")
        con.execute("DELETE FROM quote_offers WHERE draft_id=? AND quote_id IS NULL", (source.id,))
        con.execute("UPDATE drafts SET content=?, updated=? WHERE id=?",
                    (json.dumps(draft, ensure_ascii=False), int(time.time()), source.id))
        con.execute("UPDATE bindings SET revision=revision+1 WHERE generation=?", (row["generation"],))
        if brain.enabled():
            shared.publish(con, source.id, select=bool(row["active"]))


def delete_linked_task(tasks, task_id, source):
    # Same lock order as printing: acquire the inbox transaction before the drawing lock.
    with db() as con:
        for row in con.execute("SELECT id,uid,generation,json_extract(content,'$.taskId') AS task_id FROM drafts").fetchall():
            if row["task_id"] == task_id or (source and task_source(row["uid"], row["id"]) == source):
                weixin_tasks.retire(con, row)
        tasks.delete_task(task_id)
        con.execute("DELETE FROM hub.checkpoints WHERE task=?", (task_id,))


@router.post("/code")
def issue_code(user=Depends(entry)):
    if not enabled():
        raise HTTPException(503, "管理员尚未启用微信接单")
    code = secrets.token_hex(6).upper()
    with db() as con:
        if con.execute("SELECT 1 FROM bindings WHERE uid=?", (user["uid"],)).fetchone():
            raise HTTPException(409, "请先解除原绑定")
        con.execute("INSERT OR REPLACE INTO codes VALUES (?,?,?)", (user["uid"], digest(code), int(time.time()) + 600))
    return {"command": "绑定 " + code}


@router.delete("/binding")
def unbind(user=Depends(entry)):
    with db() as con:
        shared.forget(con, user["uid"])
        con.execute("DELETE FROM codes WHERE uid=?", (user["uid"],))
        con.execute("DELETE FROM bindings WHERE uid=?", (user["uid"],))
        brain.cleanup(con)
    return {"ok": True}


@router.get("/drafts")
def inbox(user=Depends(entry)):
    with db() as con:
        bound = con.execute("SELECT 1 FROM bindings WHERE uid=?", (user["uid"],)).fetchone()
        rows = con.execute("SELECT * FROM drafts WHERE uid=? AND (json_extract(content,'$.erpVersion') IS NULL "
                           "OR json_extract(content,'$.linkedVersion') IS NOT NULL) "
                           "ORDER BY updated DESC, rowid DESC", (user["uid"],))
        items = []
        for row in rows:
            content = json.loads(row["content"])
            values = {f["key"]: f["value"] for f in content["fields"]}
            dimensions = f"{values['dw']} × {values['dh']}" if values.get("dw") and values.get("dh") else ""
            items.append({"id": row["id"], "updated": row["updated"], "title": " · ".join(
                str(values[k]) for k in ("dhdw", "door_type", "ys") if k in values) or "待补充客户",
                "dimensions": dimensions, "taskId": content.get("taskId"), "syncNote": content.get("syncNote"),
                "question": content["question"]})
    return {"enabled": enabled(), "bound": bool(bound), "account": account_label(user["uid"], user), "items": items}


@router.get("/drafts/{draft_id}")
def read_draft(draft_id: str, user=Depends(entry)):
    with db() as con:
        row = con.execute("SELECT content FROM drafts WHERE uid=? AND id=?", (user["uid"], draft_id)).fetchone()
        if not row:
            raise HTTPException(404, f"账号 {account_label(user['uid'], user)} 找不到这份草稿。请在微信发“查询绑定”核对账号，草稿保留 30 天。")
        return json.loads(row["content"])


@router.delete("/drafts/{draft_id}")
def remove_draft(draft_id: str, user=Depends(entry)):
    with db() as con:
        row = con.execute("SELECT generation FROM drafts WHERE uid=? AND id=?", (user["uid"], draft_id)).fetchone()
        if not row:
            raise HTTPException(404, "草稿不存在或已过期")
        con.execute("UPDATE bindings SET revision=revision+1 WHERE generation=?", (row["generation"],))
        con.execute("DELETE FROM drafts WHERE id=?", (draft_id,))
    return {"ok": True}


class Message(BaseModel):
    peer: str = Field(pattern=r"^[a-f0-9]{64}$")
    mid: str = Field(min_length=1, max_length=200)
    text: str = Field(default="", max_length=24000)
    images: list[str] = Field(default_factory=list, max_length=3)
    quoted: bool = False
    auto_delivery: bool = False
    delivery: str = Field(default="", pattern=r"^[a-f0-9]{32}$")


def bind(con, peer, code):
    row = con.execute("SELECT uid FROM codes WHERE digest=?", (digest(code.upper()),)).fetchone()
    if not row:
        return "绑定码无效或已过期，请在 ERP 重新生成。"
    account = check_user(row["uid"])
    con.execute("INSERT INTO bindings VALUES (?,?,?,0)", (peer, row["uid"], secrets.token_hex(16)))
    if brain.enabled():
        shared.pull(con, row["uid"])
    con.execute("DELETE FROM codes WHERE uid=?", (row["uid"],))
    return f"已绑定 ERP 账号：{account}。直接发客户、门型和尺寸就可以了。也可以发“新单：客户和参数”另开一单，发“查看草稿”核对。\n\n" + MENU


def needs_entry(con, generation, now):
    # Reuse receipts so a gateway restart cannot repeat the welcome message.
    last = con.execute("SELECT MAX(created) FROM receipts WHERE generation=?", (generation,)).fetchone()[0]
    midnight = now - (now + 8 * 3600) % 86400
    return last is None or last < midnight or now - last >= 6 * 3600


GROUPS = {
    "基本信息": ("dhdw", "product_name", "sl", "door_type"),
    "尺寸和开向": ("dw", "dh", "light_w", "light_h", "sel_kx", "sel_nk", "qc_height"),
    "门体": ("ys", "mshd", "zmks", "fmks"),
    "包套": ("trim_front_in", "trim_style_outer", "trim_back_in", "trim_style_inner"),
    "五金": ("zmls", "fmls", "st_val", "sel_hys", "fingerprint_lock"),
}


OPTIONAL_GROUPS = {
    "订单": ("ddh", "gdmc", "dhrq"),
    "规格": ("material", "qh", "mother_door_width", "mid_clear_width"),
    "五金": ("handle_size", "hysl", "lock_core_height"),
    "结构": ("sel_qc", "glass_spec", "has_pillar", "has_outer", "has_inner"),
    "安装": ("frame_assembly", "installation_method"),
    "车间": ("sm",),
}


class Review(NamedTuple):
    required: str
    note: str
    new_keys: list[str]
    form: dict


def review(fields, questions, asked=(), *, base=None, inspect_only=False):
    patch = {f["key"]: f["value"] for f in fields}
    try:
        result = subprocess.run(["node", str(RULES)], input=json.dumps({"patch": patch, "base": base, "inspectOnly": inspect_only}),
                                capture_output=True, encoding="utf8", check=True, timeout=8)
        report = json.loads(result.stdout)
        issues, defaults, checks = report["issues"], report["defaults"], report["checks"]
        form = report["proposed"]
        optional = {k: label for k, label in report["optional"].items() if k not in asked}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        raise HTTPException(503, "表单规则不可用，请检查接单服务构建") from None

    # Do not ask twice when the model also flagged a missing form field.
    listed = (issues.keys() | report["optional"].keys()) & FIELDS.keys()
    covered = {CLARIFICATIONS[k] for k in listed}
    covered.update(f"{FIELDS[k]}的依据不清楚，可以再确认一下吗？" for k in listed)
    checks.extend(q for q in questions if q not in covered)
    if "fingerprint_lock" in issues:
        issues["fingerprint_lock"] = "指纹锁型号（不配请写“无”）"
    lines = []
    for title, keys in GROUPS.items():
        labels = [issues.pop(k) for k in keys if k in issues]
        if labels:
            lines.append(title + "：" + "、".join(labels))
    if issues:
        lines.append("其他：" + "、".join(issues.values()))
    if defaults:
        lines.append("预填值（请回复具体内容确认）：" + "、".join(defaults))
    lines.extend("需核对：" + item for item in dict.fromkeys(checks))
    required = ""
    if lines:
        required = "请补充或确认以下必填项（可分次回复）：\n" + "\n".join(
            f"{i}. {line}" for i, line in enumerate(lines, 1))
    prompts = []
    if optional:
        prompts.append("选填项（只问一次，不回复就留空或保留原值）：")
        for title, keys in OPTIONAL_GROUPS.items():
            labels = [optional[k] for k in keys if k in optional]
            if labels:
                prompts.append(title + "：" + "、".join(labels))
    return Review(required, "\n".join(prompts), list(optional), form)


def review_order(draft):
    if not draft.get("erpVersion"):
        return review(draft["fields"], draft.get("questions", []))
    form = weixin_tasks.live_form(draft)
    dimensions = ("light_w", "light_h") if form.get("use_light_size") else ("dw", "dh")
    missing = [FIELDS[key] for key in ("dhdw", *dimensions, "door_type", "ys", "zmks", "fmks", "zmls", "fmls", "sl")
               if not form.get(key)]
    checks = review([], [], base=form, inspect_only=True)
    required = "、".join(missing) if missing else checks.required
    if required:
        required = "请在 ERP 核对原单：" + required
    return Review(required, "", [], form)


def describe(fields):
    def show(value):
        return ("是" if value else "否") if isinstance(value, bool) else str(value)
    return "，".join(f"{f['label']}：{show(f['value'])}" for f in fields)


def print_hint():
    return "可发“生成线稿”、“生成正面效果图订单”，或发单价报价。"


def summary(draft, form=None):
    details = describe([f for f in draft["fields"] if f["key"] != "sm"])
    if draft.get("erpVersion"):
        return "【ERP 绘图任务】\n" + details + "\n" + revision.notes(weixin_tasks.live_form(draft))
    if not draft["question"]:
        task = weixin_tasks.catalog().get(draft["taskId"]) if draft.get("taskId") else None
        if task:
            form = task["params"]
        details += "\n" + revision.notes(form or {f["key"]: f["value"] for f in draft["fields"]})
    else:
        details += "\n车间生产批注（手填）：" + str(next((f["value"] for f in draft["fields"] if f["key"] == "sm"), "") or "未填写")
    return details + "\n" + (
        draft["question"] or "必填项已齐。" + print_hint())


def sync_drawing(app, uid, account, draft_id, data, form):
    if data["question"]:
        data["syncNote"] = "草稿待补充，未更新原任务。"
        return
    try:
        explicit_date = any(field["key"] == "dhrq" for field in data["fields"])
        task_id, warning = app.sync_weixin_task(form, task_source(uid, draft_id), data.get("taskId", ""), account,
                                               explicit_date=explicit_date)
        data.update(taskId=task_id, syncNote=warning)
        if not warning:
            data["linkedVersion"] = weixin_tasks.version(weixin_tasks.catalog()[task_id])
    except (ValueError, OSError, HTTPException):
        logging.getLogger(__name__).exception("Failed to sync Weixin drawing")
        data["syncNote"] = "任务同步失败，草稿已保留。请核对后发“同步到ERP”重试。"


def drawing_status(data):
    task_id = data.get("taskId")
    note = data.get("syncNote")
    if task_id:
        return f"ERP 任务 {task_id}：" + (note or "已同步到待绘制，未送审。")
    return note or ""


def compact_request(text):
    return re.sub(r"[\s，,。.!！?？、~～：:]+", "", text)


def composite_request(compact, draft):
    """Recognize the sheet and its render together, in either order."""
    sheet = r"(?:(?:订货单|订单)(?:线稿)?图?|线稿(?:订货单|订单)?图?|单子)"
    render = r"(正反面|正面和?[反背]面|双面|正面|反面|背面)?(?:效果图|渲染图)"
    attach = r"(?:带上?|带有|附带|附上|加上?|包含|有|配上?)"
    match = re.fullmatch(
        r"(?P<request>.{0,80}?)"
        rf"(?:{attach}?{render}的?{sheet}|{sheet}(?:上|里|中)?(?:需要|要|记得)?{attach}?{render}的?)"
        r"(?:给我|吧|好吗|可以吗|谢谢)?", compact)
    if not match:
        return None

    # A name or door type is a reference to this draft, never permission to switch orders.
    fields = {f["key"]: f["value"] for f in draft["fields"]} if draft else {}
    customer = compact_request(fields.get("dhdw") or "")
    kind = compact_request(fields.get("door_type") or "")
    refs = {"这单", "这个单子", "本单", "当前订单", "这个订单", customer, kind}
    if customer and kind:
        refs.update({customer + kind, customer + "的" + kind})
    reference = "(?:" + "|".join(re.escape(v) for v in refs if v) + ")的?"
    verb = r"(?:直接|重新|再)?(?:生成|出|做|发|打印|查看|来|合成|弄)(?:一下)?(?:一?[份张个])?"
    request = match["request"]
    if not re.fullmatch(
        r"(?:麻烦|请)?你?(?:帮我|给我|我要|我想要|给|把)?"
        rf"(?:{reference}(?:{verb})?|(?:{verb})?(?:{reference})?)", request
    ):
        if re.search(r"不|别|取消|改|换|新单|调整|暂停", request):
            return None
        return "check_order"
    side = match[2] or match[3]
    return {None: "front", "正面": "front", "背面": "back", "反面": "back"}.get(side, "both")


def drawing_control(text):
    # Only explicit approval can spend money. Never infer it from a question,
    # a generic yes, quoted content, or an AI extraction result.
    if text.strip("。！! ") in {"确认生成效果图", "确认渲染"}:
        return "confirm"
    if compact_request(text) in {"取消", "取消生成", "取消生成效果图", "先不生成", "不用生成效果图"}:
        return "cancel"
    return None


def drawing_request(text, draft=None):
    # Match the whole utterance: never plot the old draft when a message also
    # contains corrections, e.g. “门宽改成1850，再生成线稿”.
    command = drawing_control(text)
    if command:
        return command
    compact = compact_request(text)
    if compact in {"查看效果图", "查看效果图订单", "查看渲染进度", "效果图好了吗", "取效果图", "再发一次效果图",
                    "生成了没有", "生成了吗", "生成好了吗", "出图了吗", "图好了吗", "效果图生成了吗", "渲染好了吗"}:
        return "view"
    order = re.fullmatch(r"(?:把)?(?:效果图)?(?:放到|贴到|覆盖到)线稿图?的?(正面|背面|反面|正反面)上去?", compact)
    if order:
        return {"正面": "front", "反面": "back", "背面": "back"}.get(order[1], "both")
    composite = composite_request(compact, draft)
    if composite:
        return composite
    match = re.fullmatch(
        r"(?:好的?|是的?|对的?|嗯嗯?|行|可以|没问题|确认)?"
        r"(?:麻烦你?|请你?|能不能|可以)?(?:帮我|给我|我要|我想|想要)?"
        r"(?:按|用|就按)?(?:这单|本单|当前订单|这个订单|这张单子)?"
        r"(?:重新|再|直接|现在|先)?(?:生成|出|画|发给我|发我|发|打印|做|查看|看一?下|看看|来)?"
        r"(?:一下|一?张|一?份|个)?(?P<kind>线稿图?|线图|效果图|渲染图)"
        r"(?:发给我|给我看看|看看|看一下)?(?:好吗|可以吗|吧|吗|呢|谢谢)?", compact,
    )
    if match:
        return "effect" if match["kind"] in ("效果图", "渲染图") else "sheet"
    return None


async def understand(body, draft, recent=(), render=None, quote=None, agent=None):
    context = {"known": {f["key"]: f["value"] for f in draft["fields"]},
               "question": draft.get("last_prompt", draft["question"]),
               "history": "" if draft.get("erpVersion") or brain.enabled() else draft["text"][-1500:]}
    if agent is not None:
        context["agent"] = agent
        context["known"] = {k: str(v)[:100] if isinstance(v, str) else v for k, v in context["known"].items()
                            if k in {"dhdw", "door_type", "dw", "dh", "ys", "zmks", "fmks", "sl"}}
        context["question"] = context["question"][:800]
    if recent:
        context["recent"] = recent
    if render:
        context["render"] = render
    if quote:
        context["quote"] = quote
    def encode():
        return json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    if agent is not None:
        while len(encode()) > 12000 and agent["turns"]:
            agent["turns"] = agent["turns"][1:]
        if len(encode()) > 12000:
            raise ValueError("微信业务上下文过长")
        if agent.get("phase") != "intake":
            return await brain.converse(body.text, context)
        context = {key: context[key] for key in ("known", "question")}
        # The field extractor needs the same clarification as the planner. Only
        # the current message remains admissible as evidence for a changed value.
        if agent.get("turns"):
            context["recentDialogue"] = agent["turns"][-2:]
    return await extract_fields(Intake(text=body.text, images=body.images, context=encode()),
                                weixin=True, entry_only=agent is not None)


def empty_draft():
    return {"fields": [], "text": "", "question": "", "turn": 0}


def independent_order(body, result):
    if result.get("orderIntent") != "new" or CLARIFICATIONS["multiple"] in result["questions"]:
        return False
    fields = {f["key"]: f for f in result["fields"]}
    name = fields.get("dhdw")
    return bool(name and len(fields) > 1 and name["value"] in name["quote"] and name["quote"] in body.text)


def received(fields):
    items = {field["key"]: field for field in fields}
    parts = []
    if "dhdw" in items:
        parts.append(items.pop("dhdw")["value"])
    if "door_type" in items:
        parts.append(items.pop("door_type")["value"])
    for width, height, label in (("dw", "dh", "门框"), ("light_w", "light_h", "见光")):
        if width in items and height in items:
            parts.append(f"{label} {items.pop(width)['value']} × {items.pop(height)['value']} mm")
    if items:
        parts.append(describe(items.values()))
    return "收到，" + "，".join(parts) + "。" if parts else "这条消息里还没有能确定的参数。"


async def advance(body, draft, result):
    fields = {f["key"]: f for f in draft["fields"]}
    if result.get("lookup") and not result["fields"] and not result["questions"]:
        answers = [describe([fields[k]]) if k in fields else f"{FIELDS[k]}：未填写" for k in result["lookup"]]
        prefix = f"ERP 任务 {draft['taskId']}：" if draft.get("erpVersion") else "当前草稿："
        return None, prefix + "，".join(answers) + "。", None
    if draft.get("taskId"):
        return None, "当前查看的是 ERP 原单，这条消息没有改动订单。请说明要核对的参数或修改要求。", None
    updates = {f["key"]: f for f in result["fields"]}
    if "sm" in updates:
        updates["sm"]["value"] = revision.note_value(updates["sm"], fields.get("sm", {}).get("value"))
    old = fields.get("dhdw", {}).get("value")
    name = updates.get("dhdw", {}).get("value")
    if draft["turn"] and (result.get("orderIntent") in ("new", "clarify") or (old and name and name != old)):
        return None, (f"我正在跟进{old or '当前客户'}这单。是要给{name or '另一位客户'}另开一单吗？"
                      "这条暂未合并。另开请发“新单：客户和参数”，修改请说明要改哪一项。"), None
    if draft["turn"] and not updates and not result["questions"] and not body.images:
        # Chatter isn't an order edit and must not clear unresolved questions.
        return None, draft["question"] or "这条消息没有改动订单。要看线稿、生成效果图，还是修改参数？", None
    # A correction must not leave mutually exclusive dimensions or disabled trim in review.
    for keys, other in [(("dw", "dh"), ("light_w", "light_h")), (("light_w", "light_h"), ("dw", "dh"))]:
        if updates.keys() & set(keys) and not updates.keys() & set(other):
            for key in other:
                fields.pop(key, None)
    for side, width in (("outer", "trim_front_in"), ("inner", "trim_back_in")):
        if updates.get("has_" + side, {}).get("value") is False:
            for key in (width, "trim_style_" + side):
                fields.pop(key, None)
                updates.pop(key, None)
    for prefix in ("", "back_"):
        style = prefix + "door_panel_style"
        if style in updates and updates[style]["value"] != fields.get(style, {}).get("value"):
            for zone in "abc":
                fields.pop(prefix + "panel_three_col_" + zone, None)
                fields.pop(prefix + "panel_fill_" + zone, None)
    if "door_type" in updates:
        if updates["door_type"]["value"] != "子母门":
            fields.pop("mother_door_width", None)
        if updates["door_type"]["value"] not in ("四开门", "折叠四开门", "两定两开"):
            fields.pop("mid_clear_width", None)
    if updates.get("sel_qc", {}).get("value") == "无":
        fields.pop("qc_height", None)
    fields.update(updates)
    turn = draft["turn"] + 1
    for field in updates.values():
        field["turn"] = turn
    text = "\n".join(filter(None, [draft["text"], body.text, f"[图片 {len(body.images)} 张]" if body.images else ""]))
    if len(text) > 24000:
        return None, "草稿原文已超过 24000 字，本条未保存，请到 ERP 核对。", None
    # Track prompts separately from confirmed values. Optional fields never block review.
    asked = draft.get("asked_optional", [])
    report = await run_in_threadpool(review, list(fields.values()), result["questions"], asked)
    question, note, new_keys = report.required, report.note, report.new_keys
    prompt = "\n\n".join(filter(None, (question, note)))
    data = {"fields": list(fields.values()), "questions": result["questions"],
            "asked_optional": asked + new_keys, "last_prompt": prompt,
            "text": text, "turn": turn, "question": question}
    if draft.get("taskId"):
        data["taskId"] = draft["taskId"]
        if draft.get("linkedVersion"):
            data["linkedVersion"] = draft["linkedVersion"]
    if not question:
        if draft["turn"] and not draft["question"] and updates:
            return data, "\n\n".join(filter(None, (
                "已更新：" + describe(updates.values()) + "。" + print_hint(), note))), report.form
        return data, "\n\n".join(filter(None, (summary(data, report.form), note))), report.form
    return data, received(updates.values()) + "\n" + prompt, None


AUTO_PENDING = "正在生成，做好后我会直接把图发到这里，不用再问进度。"


def delivery_for(con, body):
    # A ticket can only fetch its original sides for this binding and unchanged draft.
    return con.execute(
        "SELECT j.*, d.content, d.generation, b.uid FROM deliveries j JOIN drafts d ON d.id=j.draft_id "
        "JOIN bindings b ON b.generation=d.generation AND b.uid=d.uid JOIN effects e ON e.draft_id=d.id "
        "WHERE j.ticket=? AND b.peer=? AND (d.active=1 OR j.numbered=1) AND (j.task_id='' OR j.task_id=e.task_id) "
        "AND (j.back_id='' OR j.back_id=e.back_id)", (body.delivery, body.peer)).fetchone()


async def poll_delivery(body, app):
    with db() as con:
        job = delivery_for(con, body)
    if not job:
        return {"status": "stale"}
    check_user(job["uid"])
    for task_id in filter(None, (job["task_id"], job["back_id"])):
        task = await run_in_threadpool(weixin_effect.render_db.get_task, task_id)
        if task and task["status"] in ("pending", "running"):
            return {"status": "pending"}
    draft = json.loads(job["content"])
    report = await run_in_threadpool(review_order, draft)
    if report.required:
        result = weixin_effect.Effect("订单参数需要核对，请发“查看草稿”。")
    else:
        result = await weixin_effect.prepare("view", {**job, "offer": ""}, report.form, app)
    check_user(job["uid"])
    with db() as con:
        if not delivery_for(con, body):
            return {"status": "stale"}
        con.execute("DELETE FROM deliveries WHERE ticket=?", (body.delivery,))
        if result.image is not None and brain.enabled():
            work.handoff(con, job["generation"], job["draft_id"], draft["turn"], "render")
            shared.publish(con, job["draft_id"])
    if result.image is None:
        return {"status": "failed", "reply": result.reply}
    return Response(result.image, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


def order_state(con, row):
    draft = json.loads(row["content"]) if row else empty_draft()
    state = row and con.execute("SELECT * FROM effects WHERE draft_id=?", (row["id"],)).fetchone()
    return draft, state, weixin_quote.previous_for(con, row, draft)


def render_context(state):
    offer = state["offer"] if state and state["expires"] > time.time() else ""
    mode = offer.partition(":")[0] or (state["display"] if state else "preview")
    return offer, "effect" if mode == "preview" else mode


def recap(current, state, pending, quote):
    if not current:
        return "还没有选定订单。可以发客户名和要求，或发“最近订单”选一单。"
    subject = weixin_orders.label(current) + "\n"
    offer, mode = render_context(state)
    target = weixin_effect.ORDERS.get(pending["mode"] if pending else mode, "单张正面效果图")
    if pending and not pending["image"]:
        return subject + f"要做{target}，还没收到可用的色板。请再发一张图，收到后我会先跟你核对。"
    if pending and not offer:
        return subject + "已收到一张图片，还没用它改图。发“如图颜色”按它配色，或发“按图录入”识别订单资料。"
    if offer:
        tone = weixin_effect.TONES.get(weixin_effect.offer_tone(offer), "").split("，")[0]
        source = "按刚发的微信色板配色" if pending else "本次没有附加新色板"
        return subject + f"待确认：{target}，{source}" + (f"，{tone}" if tone else "") + "。还没开始这次渲染，订单色号不变。"
    if quote and not quote["quote_id"] and quote["expires"] > time.time():
        return subject + "这单有一份报价待确认，尚未保存。请核对前面的明细，确认无误再发“确认报价”。"
    if state and any(weixin_effect.task_ids(state).values()):
        return subject + f"上次出图请求是{target}。当前没有待确认的新色板。要换颜色，可以先发一张色板，再说希望怎么调。"
    return subject + "这是我当前跟进的订单。还没确定你要调整哪一项，暂时没有改动。"


def propose_plan_sheet(jobs, version):
    payload = {"source": version.source, "changes": version.changes()}
    return brain.propose_job(jobs, version.row_id, version.turn, "线稿", payload,
                             cad.describe(version) + "\n临时线稿（非生产单）")


def focus_delivery(con, binding, version, kind):
    """Follow a validated, unnumbered delivery without selecting a customer during inspection."""
    generation = binding["generation"]
    current = con.execute("SELECT id FROM drafts WHERE generation=? AND active=1", (generation,)).fetchone()
    if not current or current["id"] != version.row_id:
        if current:
            con.execute("UPDATE drafts SET active=0 WHERE generation=? AND active=1", (generation,))
            con.execute("UPDATE effects SET offer='', expires=0 WHERE draft_id=?", (current["id"],))
        selected = con.execute("UPDATE drafts SET active=1 WHERE id=? AND uid=? AND generation=?",
                               (version.row_id, binding["uid"], generation))
        if not selected.rowcount:
            raise HTTPException(409, "所选订单已变化，请重新选择")
        con.execute("UPDATE retired_drafts SET active=0 WHERE generation=? AND active=1", (generation,))
        con.execute("DELETE FROM quote_choices WHERE generation=?", (generation,))
    con.execute("INSERT OR REPLACE INTO focus VALUES (?,?)", (version.row_id, kind))


def deliver_plan_sheet(binding, body, version, request, job=None):
    """A trial drawing never enters the draft publishing path, even on an unsynced order."""
    if "image/jpeg" not in request.headers.get("accept", ""):
        raise HTTPException(406, "请更新微信接单插件后再取方案线稿。")
    check_user(binding["uid"])
    with db() as con:
        brain.stale(con, binding)
        cad.validate(con, binding, version)
    try:
        image = request.app.state.render_weixin_sheet({**version.form, "order_title": "临时方案图（非生产单）"})
        if not image:
            raise ValueError("empty sheet")
    except Exception:
        raise HTTPException(503, "临时线稿生成失败，未修改原单。") from None
    check_user(binding["uid"])
    with db() as con:
        brain.stale(con, binding)
        cad.validate(con, binding, version)
        if job:
            brain.claim(con, binding["generation"], job, int(time.time()))
        else:
            focus_delivery(con, binding, version, "sheet")
            cad.remember_plans(con, binding["generation"], [(version, "sheet")])
            brain.remember(con, binding["generation"], version.row_id, body.text,
                           "已返回临时方案线稿。\n" + cad.describe(version))
        work.handoff(con, binding["generation"], version.row_id, version.turn, "sheet")
        shared.publish(con, version.row_id, select=not job)
        brain.save_batch(con, binding, body.mid, [], "本条临时线稿已处理，未修改原单。")
    return Response(image, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


def deliver_versions(binding, body, outputs, request):
    if len(outputs) == 1 and outputs[0][1] == "sheet":
        return deliver_plan_sheet(binding, body, outputs[0][0], request)
    check_user(binding["uid"])
    with db() as con:
        brain.stale(con, binding)
        sheets = sum(kind == "sheet" for _, kind in outputs)
        if sheets and not brain.room_for_jobs(con, binding["generation"], sheets):
            return brain.save_batch(con, binding, body.mid, [], "待办较多，请先核对待办。本组方案尚未交付。")
        con.execute("SAVEPOINT delivery")
        replies, jobs = [], []
        for version, kind in outputs:
            message = cad.describe(version)
            if kind != "dxf":
                cad.validate(con, binding, version)
            if kind == "estimate":
                message += "\n" + version.summary
            elif kind == "dxf":
                message += "\n" + cad.issue(con, binding, version, ERP_HOME)
            elif kind == "sheet":
                message = propose_plan_sheet(jobs, version)
            replies.append(message)
        reply = "\n\n".join(replies)
        if len(reply.encode()) > 10500:
            con.execute("ROLLBACK TO delivery")
            return brain.save_batch(con, binding, body.mid, [], "方案明细过多，未交付，请减少本次交付数量。")
        cad.remember_plans(con, binding["generation"], outputs)
        if len(outputs) == 1 and outputs[0][1] == "estimate":
            work.delivered_trial(con, binding["generation"], outputs[0][0])
        for version, kind in outputs:
            if kind != "sheet":
                work.handoff(con, binding["generation"], version.row_id, version.turn, kind)
        if len({v.row_id for v, _ in outputs}) == 1:
            if not jobs:
                focus_delivery(con, binding, *outputs[-1])
            # Do not persist download tokens or other customers' variants in conversation history.
            brain.remember(con, binding["generation"], outputs[0][0].row_id, body.text,
                           "\n".join(cad.describe(v) for v, _ in outputs))
        delivered = {v.row_id for v, _ in outputs}
        for draft_id in delivered:
            shared.publish(con, draft_id, select=len(delivered) == 1 and not jobs)
        return brain.save_batch(con, binding, body.mid, jobs, reply)


async def batch_request(binding, body, steps, app, *, rate_job=None, chosen=None):
    uid = binding["uid"]
    with db() as con:
        brain.stale(con, binding)
        if rate_job:
            plans = [(None, weixin_agent.Plan(chosen.row, quote=weixin_quote.intent(chosen.command)))]
            error = ""
        else:
            plans, error = brain.prepare_plans(con, binding, steps)
        if error:
            return brain.save_batch(con, binding, body.mid, [], error)
        batch = []
        for step, plan in plans:
            draft, state, previous = order_state(con, plan.row)
            if isinstance(plan.quote, weixin_quote.Revision):
                previous = weixin_quote.editable_for(con, plan.row, previous)
            batch.append((step, plan, draft, state, previous))
    jobs, replies, versions = [], [], {}
    for step, plan, draft, state, previous in batch:
        if plan.report:
            replies.append(plan.reply)
            continue
        row = plan.row
        if plan.quote == "ask" and not re.search(r"\d", step.text.replace(step.tool.target.customer, "")):
            reply = brain.propose(jobs, row, "单价", None, "")
        elif plan.quote:
            quote = await weixin_quote.prepare(plan.quote, previous, draft, review_order, app, task_source(uid, row["id"]))
            if quote.offer and rate_job and (json.loads(rate_job["payload"]) or {}).get("reviewed"):
                quote.offer["reviewed"] = True
            reply = brain.propose(jobs, row, "报价", quote.offer, quote.reply) if quote.offer else quote.reply
        elif plan.drawing in {"dxf", "plan_sheet"}:
            try:
                version = await run_in_threadpool(cad.prepare, row, step.tool.changes, step.text, review_order, review)
            except ToolError as exc:
                with db() as con:
                    return brain.save_batch(con, binding, body.mid, [], f"{exc}\n这组请求尚未执行。")
            kind = "dxf" if plan.drawing == "dxf" else "sheet"
            versions[len(replies)] = (version, kind)
            replies.append(cad.describe(version) if kind == "dxf" else propose_plan_sheet(jobs, version))
            continue
        elif plan.drawing:
            report = await run_in_threadpool(review_order, draft)
            if report.required:
                reply = report.required
            elif plan.drawing == "sheet":
                reply = brain.propose(jobs, row, "线稿", None, "可按这份图纸生成线稿。")
            else:
                effect = await weixin_effect.prepare(plan.drawing, state, report.form, app,
                                                     edit=plan.brief if plan.drawing == "edit" else "",
                                                     variant=plan.variant)
                reply = (brain.propose(jobs, row, "出图", effect.offer, effect.reply) if effect.offer else
                         "已有可用结果，请切换到这单查看效果图。" if effect.image else effect.reply)
        elif plan.view:
            reply = summary(draft)
        else:
            _, reply, _ = await advance(body, draft, {"fields": [], "questions": [], "lookup": step.lookup})
        replies.append(weixin_orders.label(row) + "\n" + reply)
    check_user(uid)
    with db() as con:
        brain.stale(con, binding)
        links = sum(kind == "dxf" for _, kind in versions.values())
        if sum(len(s.encode()) + 2 for s in replies) + links * (len(ERP_HOME.encode()) + 160) > 10200:
            return brain.save_batch(con, binding, body.mid, [], "这组明细过多，未新建待办，请减少本次处理的订单。")
        if versions and jobs and not brain.room_for_jobs(con, binding["generation"], len(jobs)):
            return brain.save_batch(con, binding, body.mid, [], "待办较多，请先核对待办。本组方案尚未交付。")
        if rate_job and jobs:
            brain.claim(con, binding["generation"], rate_job, int(time.time()))
        for (step, plan, *_), reply in zip(batch, replies):
            if plan.report:
                workspace.save(con, binding["generation"], plan.report)
                continue
            brain.remember(con, binding["generation"], plan.row["id"], step.text if step else chosen.command,
                           reply.partition("回复「")[0])
        for index, (version, kind) in versions.items():
            if kind == "dxf":
                replies[index] += "\n" + cad.issue(con, binding, version, ERP_HOME)
                work.handoff(con, binding["generation"], version.row_id, version.turn, "dxf")
            else:
                cad.validate(con, binding, version)
        cad.remember_plans(con, binding["generation"], versions.values())
        for draft_id in {v.row_id for v, _ in versions.values()}:
            shared.publish(con, draft_id)
        return brain.save_batch(con, binding, body.mid, jobs, "\n\n".join(replies))


@router.post("/message", dependencies=[Depends(gateway)])
async def receive(body: Message, request: Request):
    return await dispatch(body, request)


async def dispatch(body: Message, request: Request, *, expected=None):
    """Shared business turn. Each adapter authenticates its own caller before dispatch."""
    web = assistant_page.get()
    destination = None
    started = time.monotonic()
    if body.delivery:
        async with peer_slot(body.peer, polling=True):
            return await poll_delivery(body, request.app.state)
    ticket = None
    body.text = body.text.strip()
    menu = not web and not body.images and body.text.upper().strip("。！! ") in {"菜单", "你好", "您好", "ERP", "打开ERP", "网址"}
    if body.text == "接单状态" and not body.images:
        await run_in_threadpool(review, [], [])
        return {"reply": "西州 ERP 接单服务已连接，表单规则可用。"}
    async with peer_slot(body.peer):
        handled = await revision.control(db, body, request.app.state, check_user, expected=expected)
        if handled is not None:
            return handled
        with db() as con:
            if expected is not None:
                brain.stale(con, expected)
            binding = con.execute("SELECT * FROM bindings WHERE peer=?", (body.peer,)).fetchone()
            code = re.fullmatch(r"绑定\s*([0-9a-fA-F]{12})", body.text)
            if not binding:
                if code:
                    return {"reply": bind(con, body.peer, code[1])}
                return {"reply": "请先在 ERP 的微信草稿中生成绑定码并发送绑定指令。\n" +
                        (MENU if menu else ERP_HOME + "?wx=drafts")}
            uid, generation = binding["uid"], binding["generation"]
            account = check_user(uid)
            if not web and not body.images and body.text.strip("。！! ") in {"查询绑定", "绑定状态", "查看绑定"}:
                count = con.execute("SELECT COUNT(*) FROM drafts WHERE uid=? AND (json_extract(content,'$.erpVersion') IS NULL "
                                    "OR json_extract(content,'$.linkedVersion') IS NOT NULL)",
                                    (uid,)).fetchone()[0]
                return {"reply": f"已绑定 ERP 账号：{account}\n近 30 天微信草稿：{count} 份\n{ERP_HOME}?wx=drafts"}
            if not web and body.text.startswith("绑定"):
                return {"reply": f"此微信已有绑定：{account}。更换账号前请先在原 ERP 账号解除绑定。"}
            receipt = con.execute("SELECT reply FROM receipts WHERE generation=? AND mid=?", (generation, body.mid)).fetchone()
            if receipt:
                return {"reply": receipt["reply"]}
            utterance = body.text
            prior_revision = revision.pending(con, generation)
            job, chosen, notice = brain.pending_action(con, binding, body)
            if not body.images and body.text == "清空对话记忆":
                shared.forget(con, uid)
                con.execute("DELETE FROM agent_turns WHERE generation=?", (generation,))
                con.execute("DELETE FROM agent_results WHERE generation=?", (generation,))
                con.execute("DELETE FROM agent_slots WHERE generation=?", (generation,))
                con.execute("DELETE FROM agent_work WHERE generation=?", (generation,))
                con.execute("DELETE FROM agent_outputs WHERE generation=?", (generation,))
                con.execute("DELETE FROM agent_plans WHERE generation=?", (generation,))
                notice = "已清空本次绑定的对话记忆和续办记录，订单、已保存报价和待办不变。"
            if notice:
                con.execute("UPDATE bindings SET revision=revision+1 WHERE generation=?", (generation,))
                con.execute("INSERT INTO receipts VALUES (?,?,?,?)", (generation, body.mid, int(time.time()), notice))
                return {"reply": notice}
            active = con.execute("SELECT * FROM drafts WHERE generation=? AND active=1", (generation,)).fetchone()
            slot = con.execute("SELECT slot FROM agent_slots WHERE generation=?", (generation,)).fetchone()
            awaiting = slot["slot"] if slot and active and not job else ""
            supplied_rate = (weixin_quote.pending_rate(con, generation, active, awaiting, body.text)
                             if active and not job and not body.quoted and not body.images
                             and (awaiting or brain.enabled()) else None)
            if brain.enabled() and not job and not body.images and workspace.conflicting_number(con, generation, body.text):
                if supplied_rate is not None or (active and weixin_quote.follow_up(
                        con, active["id"], order_state(con, active)[2], body.text)):
                    reply = "这个数字是任务列表里的序号，还是刚才报价的回答？请带上“第几单”、报价行号或价格单位。"
                    con.execute("INSERT INTO receipts VALUES (?,?,?,?)", (generation, body.mid, int(time.time()), reply))
                    return {"reply": reply}
            paired = con.execute("SELECT * FROM paired_renders WHERE generation=?", (generation,)).fetchone()
            approving_pair = paired and not body.images and body.text.strip("。！! ") in {"确认生成效果图", "确认渲染"}
            if paired and not body.images and body.text.strip("。！! ") == "确认":
                reply = "这是两位客户的需求，请分别回复“确认报价”或“确认生成效果图”。本次未执行。"
                # A delayed retry of this message must never approve a later render.
                con.execute("INSERT INTO receipts VALUES (?,?,?,?)", (generation, body.mid, int(time.time()), reply))
                return {"reply": reply}
            if not active and not body.images and compact_request(body.text) in {
                    "查看草稿", "确认", "确认报价", "确认生成效果图", "生成线稿", "生成效果图", "查看效果图", "查看报价单"}:
                removed = con.execute("SELECT 1 FROM retired_drafts WHERE generation=? AND active=1",
                                      (generation,)).fetchone()
                if removed:
                    return {"reply": "上一单已在 ERP 删除，微信已同步移除。请发新单资料，或发“最近订单”选择其他单子。"}
            resume = not body.images and re.fullmatch(
                r"(?:就?按当前单|就这单|(?:ERP\s*)?#([0-9a-fA-F]{8})\s*)试算[。！! ]*", body.text, re.I)
            if resume:
                choice = con.execute("SELECT * FROM quote_choices WHERE generation=?", (generation,)).fetchone()
                if not choice or (not resume[1] and (not active or choice["current_id"] != active["id"])):
                    return {"reply": "没有可继续的试算，或当前订单已变化。请重新发送报价要求。"}
                body.text = (f"#{resume[1]} " if resume[1] else "") + choice["command"]
            direct = re.fullmatch(r"(?:问问?|咨询)?\s*AI\s*[:：]\s*(.*)", body.text, re.I | re.S)
            if direct and (body.images or not direct[1]):
                return {"reply": "只读咨询只接收本条文字。请在“AI：”后写下问题，不附带图片。"}
            # Identity, explicit confirmations, stable navigation and uncaptioned uploads stay local.
            # Everything else goes to the model before any keyword-based business dispatch.
            control = (menu or direct or job or resume or not body.text
                       or body.text.strip("。！! ") in {"新单", "查看草稿", "最近订单", "查看参考图", "参考图进度", "按图录入",
                                                     "确认", "取消", "不用了", "先不生成", "查看报价单", "查看效果图"}
                       or re.match(r"^(?:新单|开新单|另开一单|新订单)[\s:：,，、]|^(?:切换到|ERP\s*#|#|同步到\s*ERP)", body.text, re.I)
                       or re.fullmatch(r"(?:最近订单|最近草稿|ERP绘图任务|ERP任务|绘图任务)(?:第?\d{1,4}页?)?",
                                       compact_request(body.text), re.I)
                       or re.match(r"^(?:参考图|(?:造型)?要求)\s*[:：]", body.text)
                       or drawing_control(body.text)
                       or len(body.text) <= 7 and weixin_quote.quote_control(body.text, True))
            if brain.enabled() and active and not control and not body.images:
                control = weixin_quote.follow_up(con, active["id"], order_state(con, active)[2], body.text)
            agent_turn = brain.enabled() and not control and supplied_rate is None
            mixed = not agent_turn and not direct and not body.images and not job and weixin_agent.paired_request(body.text)
            model_first = bool(direct or mixed or agent_turn or supplied_rate is not None)
            specified = not model_first and not body.images and weixin_quote_edit.specified_hint(body.text)
            if specified:
                body.text = re.sub(r"^(?:\[语音(?:消息|转文字)?\]|【语音(?:消息|转文字)?】|语音转文字[:：])\s*[:：]?\s*", "", body.text)
            original = body.text
            # Explicit sync remains available for legacy drafts and failed automatic syncs.
            publish = not body.images and bool(re.fullmatch(r"同步到\s*ERP[。！! ]*", body.text, re.I))
            pending = active and con.execute("SELECT * FROM swatches WHERE draft_id=?", (active["id"],)).fetchone()
            design_row = active and con.execute("SELECT payload FROM design_refs WHERE draft_id=?", (active["id"],)).fetchone()
            if design_row and not body.images and compact_request(body.text) in {"查看参考图", "参考图进度"}:
                staged = weixin_design.Design(**json.loads(design_row["payload"]))
                progress = (staged.summary() + "\n已收齐，请核对上一条出图确认。"
                            if staged.ready and staged.mode != "unassigned" else staged.waiting())
                return {"reply": weixin_orders.label(active) + "\n" + progress}
            if not model_first and not body.images and re.fullmatch(
                    r"(?:你|您)?(?:能|可以)?(?:理解|明白|听懂|懂|知道)(?:了)?(?:我的?意思|我说的|我想要什么)?(?:了)?(?:吗|没|了吗|没有)",
                    compact_request(body.text)):
                _, state, quote = order_state(con, active)
                return {"reply": recap(active, state, pending, quote)}
            # Select the active order before accepting reference photos. Never infer a different
            # customer from the filenames or the design note.
            design_request, target = (None, "") if model_first else weixin_design.reference_request(body.text, len(body.images))
            if (not design_request and (body.images or (pending and pending["image"]))
                    and compact_request(body.text) in {"门扇", "门扇款式", "门板", "门框", "门套", "拉手", "纹理", "圆盘", "花枝", "线条"}):
                part = compact_request(body.text).removesuffix("款式")
                design_request = weixin_design.Design([weixin_design.ALIASES.get(part, part)])
            edit_hint = (not model_first and not body.images and not menu and
                         weixin_quote_edit.likely(body.text, active and weixin_quote.previous_for(
                             con, active, json.loads(active["content"]))))
            design_message = bool(design_request or re.match(r"^(?:请|帮我)?(?:按|用)?(?:这单|本单)?参考图\s*[:：]", body.text))
            if job:
                sample_mode, selection = "", chosen
                design_message, edit_hint, specified = False, False, False
                design_row, pending = None, None
            elif approving_pair:
                row = con.execute("SELECT * FROM drafts WHERE uid=? AND generation=? AND id=?",
                                  (uid, generation, paired["target_id"])).fetchone()
                if not row:
                    return {"reply": "另一单已变化，请重新指定出图客户。"}
                sample_mode, selection = "", weixin_orders.Selection(row, "确认生成效果图")
            elif model_first:
                sample_mode, selection = "", None
                design_message = False
            elif design_request and target:
                sample_mode, selection = "", weixin_orders.select(con, uid, generation, "切换到" + target)
                if selection and not selection.row and "未找到" in selection.reply:
                    selection = weixin_orders.Selection(reply=f"没找到“{target}”对应的订单。请核对客户名和门型，本次没用其他客户的图片。")
            elif design_message or (design_row and not body.text):
                sample_mode, selection = "", None
            else:
                sample_mode, selection = weixin_orders.color_request(
                    con, uid, generation, body.text, bool(body.images), pending)
            directed_edit = edit_hint and (body.text.startswith("#") or (
                "报价单" in body.text and not re.match(
                    r"^(?:请|麻烦)?(?:帮我|我要|我想|给我)?(?:把|将|改|调整|修改|改一下)?(?:这份|这单|当前|这个|原来的)?的?报价单", body.text)))
            if (not model_first and not publish and not design_message and not sample_mode and not selection and not body.images and not menu
                    and (specified or not edit_hint or directed_edit or "ERP" in body.text.upper())
                    and drawing_request(body.text) in (None, "check_order")):
                selection = weixin_orders.select(con, uid, generation, body.text, specified=specified)
            unresolved = selection.reply if selection and selection.unresolved else ""
            navigation_reply = selection.reply if selection and not unresolved else ""
            if selection and selection.row:
                current = selection.row
                if not sample_mode and not design_message:
                    body.text = selection.command
            else:
                current = active
            draft, state, previous_quote = order_state(con, current)
            if job and job["kind"] == "出图":
                if state and state["offer"] and state["expires"] > time.time():
                    return {"reply": "这单另有出图要求待确认，请先核对或取消单独的出图请求。"}
                state = dict(state) if state else {"display": "preview", "task_id": "", "back_id": "", "started": 0}
                state.update(offer=json.loads(job["payload"]), expires=job["expires"])
            if job and job["kind"] == "报价":
                if previous_quote and not previous_quote["quote_id"] and previous_quote["expires"] > time.time():
                    return {"reply": "这单另有报价待确认，请先核对或取消单独的试算。"}
                price = json.loads(job["payload"])
                if price.get("reviewed") and draft.get("taskId"):
                    task = weixin_tasks.catalog().get(draft["taskId"])
                    if not task or task.get("quote_status") == "已报价":
                        brain.claim(con, generation, job, int(time.time()))
                        reply = "这单已在 ERP 报价或任务已删除，未重复保存。请核对报价历史。"
                        return brain.save_batch(con, binding, body.mid, [], reply)
                previous_quote = {"request_key": ("erp:" if draft.get("erpVersion") else "") + price["key"],
                                  "expires": job["expires"], "quote_id": None, "needs_edit": 0,
                                  "payload": json.dumps(price["payload"]), "summary": ""}
            row_reply = None
            if active and not selection and not body.images and not model_first:
                row_reply = weixin_quote.follow_up(con, active["id"], previous_quote, body.text)
                if awaiting == "quoteDetail" and weixin_quote.intent(body.text, True) == "confirm":
                    row_reply = "报价细节还未核对，未保存。请先补充刚才询问的内容。"
                if isinstance(row_reply, str) and row_reply != "cancel":
                    con.execute("INSERT INTO receipts VALUES (?,?,?,?)", (generation, body.mid, int(time.time()), row_reply))
                    return {"reply": row_reply}
            if approving_pair:
                state = dict(state) if state else {"display": "preview", "task_id": "", "back_id": "", "started": 0}
                state.update(offer=paired["offer"], expires=paired["expires"])
            history = weixin_agent.recent(con, uid, generation)
            scope = "consult" if direct else (active["id"] if active else "")
            turns = brain.history(con, generation, scope) if agent_turn or direct else []
            last_tasks = workspace.context(con, generation) if agent_turn else None
            open_work = work.entries(con, generation) if agent_turn else {}
            unfinished = work.context(open_work, scope) if agent_turn else None
            progress = work.progress(con, generation, active, unfinished=open_work) if agent_turn and active else None
        if job and job["kind"] == "单价":
            return await batch_request(binding, body, [], request.app.state, rate_job=job, chosen=chosen)
        if job and job["kind"] == "线稿" and json.loads(job["payload"]) is not None:
            try:
                version = await run_in_threadpool(cad.sheet_version, chosen.row, job, review_order)
            except ToolError as exc:
                return {"reply": str(exc)}
            return await run_in_threadpool(deliver_plan_sheet, binding, body, version, request, job)
        new = body.text == "新单" and not body.images
        # An explicit new order must never send the previous customer's context to the model.
        inline = re.fullmatch(r"(?:新单|开新单|另开一单|新订单)[\s:：,，、]+(.+)", body.text, re.S)
        if inline:
            body.text = inline[1].strip()
            draft = empty_draft()
        view = body.text == "查看草稿" and not body.images
        offer, last_mode = render_context(state)
        same_order = current and current["active"] and not selection and not inline
        design = None
        design_action = ""
        staged_burst = (same_order and not design_row and not body.text and body.images and not draft["question"]
                        and ((not pending and len(body.images)>1) or (pending and pending["image"] and not offer)))
        if staged_burst:
            sample_mode = ""
            design, design_action, navigation_reply = await run_in_threadpool(
                weixin_design.stage, body.images, single=pending["image"] if pending else None)
            navigation_reply = weixin_orders.label(current) + "\n" + navigation_reply
        elif same_order and design_row and not body.images and compact_request(body.text) == "按图录入":
            stored = weixin_design.Design(**json.loads(design_row["payload"]))
            if stored.mode == "unassigned":
                body.images = ["data:image/jpeg;base64," + image for image in stored.images]
                body.text = ""
        elif not model_first and not publish and not navigation_reply and not inline and not menu and (design_message or (design_row and not selection)):
            same_draft = current and current["active"]
            staged = pending["image"] if same_draft and pending else None
            design, design_action, notice = await run_in_threadpool(
                weixin_design.collect, body.text, body.images, same_draft and design_row and design_row["payload"],
                weixin_effect.tone_request(body.text) or drawing_request(body.text, draft), offer, design_request, staged)
            if design and not current:
                design, design_action, notice = None, "", "参考图需要配一份门的线稿。请先发客户、门型和尺寸，或说要用哪位客户的订单。"
            if design and design_action == "confirm" and body.quoted:
                design_action = design.mode
            if design or notice:
                sample_mode = ""
                navigation_reply = (weixin_orders.label(current) + "\n" if current and notice else "") + notice
        # A photo on a completed draft can be a design reference, a swatch or new order data.
        # Stage it without OCR or a paid offer until the user specifies its purpose.
        has_render = any(weixin_effect.task_ids(state).values())
        stage_photo = (same_order and not navigation_reply and not design and not pending and not body.text and len(body.images) == 1
                       and (offer or has_render or not draft["question"]))
        if stage_photo:
            sample_mode = last_mode
        if same_order and pending and pending["image"] and not body.images and compact_request(body.text) == "按图录入":
            body.images = ["data:image/jpeg;base64," + base64.b64encode(pending["image"]).decode("ascii")]
            body.text = ""
        drawing = None if model_first else sample_mode or drawing_request(body.text, draft)
        if (not model_first and not design and not navigation_reply and same_order and not sample_mode and drawing in {"front","back","effect"}
                and (body.images or (not state and pending and pending["image"]))):
            design, drawing, navigation_reply = await run_in_threadpool(
                weixin_design.collect, body.text, body.images, None, drawing, offer,
                weixin_design.Design(["自动匹配"] * (len(body.images) or 1), drawing), pending["image"] if pending else None)
            design_action = drawing
        edit = re.fullmatch(r"(?:请)?(?:修改|调整|修改一下|改)(正反面|正面|反面|背面)?(?:效果图|渲染图|图)[\s:：，,]+(.+)", body.text, re.S)
        if not model_first and edit and not sample_mode:
            drawing = "edit"
        if state and not body.images and body.text.strip("。！! ") == "确认":
            drawing = "confirm" if state["offer"] else "view"
        tone = ""
        edit_text = body.text
        if design:
            drawing = design_action
        elif not model_first and same_order and not body.images:
            retry = drawing == "effect" and re.search("重新|再生成|再出", body.text)
            if pending and drawing in {"front", "back", "both", "effect"}:
                drawing = sample_mode = pending["mode"] if retry else drawing
            elif (pending and (not pending["image"] or not offer)
                  and body.text.strip("。！! ") in {"确认", "确认生成效果图", "确认渲染"}):
                # A photo by itself is not permission to spend money.
                drawing = sample_mode = pending["mode"]
            elif retry and body.quoted and not offer and has_render:
                drawing = "edit"
                edit_text = f"重新生成{weixin_effect.ORDERS.get(last_mode, '正面效果图')}，以本单上次效果图为基础，保留结构。"
            adjustment = weixin_effect.tone_request(body.text)
            if adjustment and (pending or offer):
                drawing = adjustment
            elif adjustment and has_render:
                drawing = "edit"
        switch = False
        if inline or model_first:
            view, drawing = False, None
        quote_action = supplied_rate
        if not model_first and not design and not inline and not body.images and not navigation_reply and not unresolved and not sample_mode:
            if row_reply:
                quote_action, drawing = row_reply, None
            elif specified:
                quote_action = weixin_quote_edit.specified_quote(body.text)
            elif edit_hint:
                edits = weixin_quote_edit.direct(body.text)
                if edits or not previous_quote or re.fullmatch(r"(?:请|帮我)?(?:修改|调整|改|改下|改一下)?(?:报价单的?)?单樘明细[。！! ]*", body.text):
                    quote_action = weixin_quote.Revision(body.text, edits)
            else:
                quote_action = weixin_quote.intent(body.text, previous_quote and not previous_quote["quote_id"])
        # A price question need not be a request to start a new quotation.
        ask = ((quote_action == "ask" and not re.search(r"\d", body.text) and not re.fullmatch(
            r"(?:生成|出|做)?(?:报价单?|报个价|单价)[。！! ]*", body.text))
            or (isinstance(quote_action, float) and not selection and not weixin_quote.direct_price(body.text)))
        if ask and supplied_rate is None:
            quote_action = None
        tool_action = ""
        variant = None
        chat = bool(direct)
        if direct:
            navigation_reply = await weixin_chat(direct[1], turns)
        second = None
        second_effect = None
        if not (menu or new or publish or view or drawing or quote_action or navigation_reply):
            if selection and selection.row and not original.startswith("#"):
                body.text = original
                current = active
                with db() as con:
                    draft, state, previous_quote = order_state(con, current)
            render = None
            if same_order and not body.images and (pending or offer):
                render = {"mode": pending["mode"] if pending else last_mode,
                          "hasSwatch": bool(pending and pending["image"]), "tone": weixin_effect.offer_tone(offer)}
            if same_order and not body.images and has_render:
                following = bool(history and history[0]["current"] and history[0]["action"] in {
                    "confirm", "edit", "view", "effect", "front", "back", "both"})
                render = {**(render or {}), "previousMode": state["display"], "followingImage": following}
            quote_context = None
            if previous_quote and not inline and not body.images and not agent_turn:
                quote_context = await run_in_threadpool(weixin_quote.context, previous_quote)
            caption = bool(not agent_turn and same_order and body.images and re.search(
                r"参考|照着|照这|就按|仿照|造型|风格|样子|渲染|效果图|出图|款式", body.text)
                and not re.search(r"录入|新单|订单资料|尺寸|门宽|门高|报价", body.text))
            if caption:
                render = {"mode": last_mode, "attached": len(body.images)}
            if agent_turn:
                if design_row and not body.images:
                    staged = weixin_design.Design(**json.loads(design_row["payload"]))
                    render = {**(render or {}), "attached": len(staged.images), "parts": staged.parts}
                current_name = str(weixin_agent.fields(current).get("dhdw") or "") if current else ""
                mentions = weixin_agent.mentioned_customers(body.text, include_short=True)
                if current and any(not current_name.endswith(name) for name in mentions):
                    turns, render, history = [], None, []
                    context_draft = empty_draft()
                else:
                    context_draft = draft
                if unfinished and unfinished["current"] and context_draft is draft and current:
                    with db() as con:
                        brain.stale(con, binding)
                        editable = weixin_quote.editable_for(con, current, previous_quote)
                    if editable:
                        quote_context = await run_in_threadpool(weixin_quote.context, editable)
                elif (previous_quote and context_draft is draft and history and history[0]["current"]
                        and history[0]["action"] in {"price","quote_edit","quote_info","quote_image","quote_items"}):
                    quote_context = await run_in_threadpool(weixin_quote.context, previous_quote)
                if body.images:
                    # New uploads belong to this turn; never mix them with a previous customer's staged files.
                    render = {"uploads": len(body.images), "attached": len(body.images)}
                elif render and offer:
                    if offer.count(":") >= 2:
                        render["pendingEdit"] = brain.snippet(offer.split(":", 2)[2])
                    proposal = weixin_effect.offer_variant(offer)
                    if proposal:
                        render["pendingAppearance"] = proposal["values"]
                result = await brain.decide(
                    db, binding, body, turns,
                    lambda context: understand(body, context_draft, history, render, quote_context, agent=context),
                    last_tasks=last_tasks if context_draft is draft else None,
                    progress=progress if context_draft is draft else None,
                    services=(review_order, review, request.app.state),
                    unfinished=unfinished if context_draft is draft else None,
                    quote_context=quote_context,
                    has_quote=bool((previous_quote or quote_context) and context_draft is draft), render=render,
                    awaiting=awaiting if context_draft is draft else "",
                    require_target=context_draft is not draft,
                    access="shared" if context_draft.get("erpVersion") else
                    "draft" if current and context_draft is draft else "none")
                if web and "navigate" in result:
                    return {"reply": "可以打开" + result["navigate"] + "。", "navigate": result["navigate"]}
                if web and result.get("_destination") and result.get("_plan") and result["_plan"].view:
                    destination = result["_destination"]
                if "outputs" in result:
                    return await run_in_threadpool(deliver_versions, binding, body, result["outputs"], request)
                if "steps" in result:
                    return await batch_request(binding, body, result["steps"], request.app.state)
                if result.get("_plan") and result["_plan"].review:
                    return await weixin_review.run(db, binding, body, result["_plan"], request.app.state,
                                                   review_order, task_source, check_user)
                if result.get("_plan") and result["_plan"].report:
                    report = result["_plan"].report
                    check_user(uid)
                    with db() as con:
                        brain.stale(con, binding)
                        action = result["tool"]["name"]
                        workspace.save(con, generation, report, goal=action if action != "tasks" else None)
                        return brain.save_batch(con, binding, body.mid, [], report.reply)
                if (context_draft is not draft and result["fields"] and not independent_order(body, result)):
                    result = brain.clarify("这条提到了另一位客户。要查那一单，还是另开一单？")
            else:
                result = await understand(body.model_copy(update={"images":[]}) if caption else body, draft,
                                          () if inline or body.images else history, render, quote_context)
            if not agent_turn and not body.images and not inline and not unresolved and not mixed and not specified:
                result = weixin_agent.image_followup(result, body.text, render)
            # Older models sometimes return a current-order drawing/lookup despite an explicit customer.
            if (not body.images and not inline and "tool" not in result and not result["fields"]
                    and not result["questions"] and result.get("orderIntent") not in ("new", "clarify")
                    and (result.get("drawing") in {"sheet", "effect", "front", "back", "both"} or result.get("lookup"))):
                active_name = next((f["value"] for f in draft["fields"] if f["key"] == "dhdw"), None)
                if weixin_agent.mentioned_customers(body.text) - {active_name}:
                    result["tool"] = {"name": result.pop("drawing", "lookup")}
            if mixed and not inline and "tool" not in result:
                result = {"fields": [], "questions": [], "tool": {"name": "clarify"}}
            if specified and (not isinstance(result.get("tool"), dict) or result["tool"].get("name") != "quote_items"):
                result = {"fields": [], "questions": [], "tool": {"name": "clarify"}}
            elif not specified and edit_hint and not inline and not unresolved and (not isinstance(result.get("tool"), dict)
                    or result["tool"].get("name") not in {"quote_edit", "edit"}):
                result = {"fields": [], "questions": [], "tool": {"name": "quote_edit"}}
            # Let the model decide intent, but require fresh customer evidence and order details.
            if (agent_turn and body.images and current and context_draft is draft and result.get("_plan")
                    and result["_plan"].chat and result["tool"]["name"] == "clarify"):
                design, drawing, navigation_reply = await run_in_threadpool(weixin_design.stage, body.images)
                if design:
                    tool_action = "references"
                    navigation_reply = weixin_orders.label(current) + "\n" + result["_plan"].reply
            elif caption and (not isinstance(result.get("tool"), dict) or result["tool"].get("name") not in {"effect", "front", "back"}):
                design, drawing, navigation_reply = await run_in_threadpool(weixin_design.stage, body.images)
            elif "tool" in result and not inline and (not body.images or caption or agent_turn):
                with db() as con:
                    brain.stale(con, binding)
                    plan = result.get("_plan") or weixin_agent.plan(
                        con, uid, generation, body.text, result, FIELDS, unresolved=bool(unresolved), render=render)
                    variant = plan.variant
                    if plan.brief:
                        edit_text = plan.brief
                    chat = plan.chat
                    if plan.render_row:
                        other_draft, other_state, _ = order_state(con, plan.render_row)
                        second = plan.render_row, other_draft, other_state
                    if plan.row:
                        current = plan.row
                        draft, state, previous_quote = order_state(con, current)
                        if agent_turn and isinstance(plan.quote, weixin_quote.Revision):
                            previous_quote = weixin_quote.editable_for(con, current, previous_quote)
                        tool_action = result["tool"]["name"]
                        if plan.drawing and result["tool"].get("colorSample"):
                            sample_mode = plan.drawing
                navigation_reply, drawing, quote_action, view = plan.reply, plan.drawing, plan.quote, plan.view
                if drawing in {"dxf", "plan_sheet"}:
                    try:
                        version = await run_in_threadpool(cad.prepare, plan.row, result["tool"].get("changes"),
                                                         body.text, review_order, review)
                    except ToolError as exc:
                        with db() as con:
                            kind = "CAD" if drawing == "dxf" else "线稿"
                            return brain.save_batch(con, binding, body.mid, [], f"{exc}\n未生成 {kind}，原单未改。")
                    kind = "dxf" if drawing == "dxf" else "sheet"
                    return await run_in_threadpool(deliver_versions, binding, body, [(version, kind)], request)
                if body.images and plan.row and plan.drawing and not sample_mode and not plan.design:
                    brief = plan.brief or (variant or {}).get("brief") or body.text
                    plan = plan._replace(design=weixin_design.Design(["自动匹配"] * len(body.images), plan.drawing, brief[:500]))
                if (agent_turn and plan.row and current["active"] and plan.drawing in {"effect", "front", "back"}
                        and not sample_mode and not plan.design and not variant):
                    if design_row:
                        design, drawing, navigation_reply = await run_in_threadpool(
                            weixin_design.collect, plan.brief or body.text, [], design_row["payload"], plan.drawing, offer)
                    elif pending and pending["image"] and not offer:
                        plan = plan._replace(design=weixin_design.Design(["自动匹配"], plan.drawing, (plan.brief or body.text)[:500]))
                if plan.design:
                    design, drawing, navigation_reply = await run_in_threadpool(
                        weixin_design.collect, body.text, body.images, design_row["payload"] if design_row and current["active"] else None,
                        None, "", plan.design,
                        pending["image"] if pending and current["active"] else None)
                    if navigation_reply:
                        navigation_reply = weixin_orders.label(current) + "\n" + navigation_reply
                if specified and not plan.row:
                    navigation_reply = unresolved or (plan.reply if plan.reply != weixin_agent.UNCLEAR else weixin_quote_edit.ITEM_QUESTION)
                elif edit_hint and plan.reply == weixin_agent.UNCLEAR and not unresolved and not directed_edit:
                    navigation_reply = ""
                    quote_action = weixin_quote.Revision(body.text, [])
                if plan.change:
                    result = {"fields": [plan.change], "questions": []}
                elif tool_action == "revise":
                    with db() as con:
                        brain.stale(con, binding)
                        subject_turns = brain.history(con, generation, current["id"])
                    result = await understand(body, draft, agent={"phase": "intake", "turns": subject_turns})
                    if result.get("drawing") or result.get("tool") or result.get("orderIntent") in ("new", "clarify"):
                        navigation_reply = "请核对是修改当前单还是另开新单。原单未修改。"
            elif unresolved:
                navigation_reply = unresolved
            elif ask and not result.get("lookup"):
                quote_action = "ask"
            elif inline or (current and independent_order(body, result)):
                switch = True
                draft = empty_draft()
            elif result.get("orderIntent") not in ("new", "clarify") and not re.search(
                r"别|不|取消|暂停|修改|改成|改为", body.text
            ):
                if not result["fields"] and not result["questions"]:
                    drawing = result.get("drawing")
                    # Don't silently drop the requested rendering or the order sheet.
                    if (drawing in {"sheet", "effect"} and re.search(r"订单|订货单|线稿", body.text)
                            and re.search(r"效果图|渲染图", body.text)):
                        drawing = "check_order"
        # Both short replies and model-interpreted requests must revise the same
        # active offer. The model cannot pick a file, a different customer or approval.
        if drawing in weixin_effect.TONES:
            if not same_order or not (pending or offer):
                navigation_reply = "当前没有待确认的调色请求。请先选定订单并发送出图要求。"
            elif ":color-" in offer and not pending:
                navigation_reply = "这次色板已失效，请重新发色板和调色要求。"
            else:
                tone, drawing = drawing, last_mode
                if pending:
                    drawing = sample_mode = pending["mode"]
                elif offer.count(":") >= 2:
                    drawing, edit_text = "edit", offer.split(":", 2)[2]
        elif same_order and sample_mode:
            tone = weixin_effect.offer_tone(offer)
        if (agent_turn and drawing == "edit" and current and current["active"] and same_order
                and offer.count(":") >= 2 and not tone):
            prior = offer.split(":", 2)[2]
            if edit_text != prior:
                edit_text = f"{prior}\n补充要求（冲突时以本次为准）：{edit_text}"
            tone = weixin_effect.offer_tone(offer)
        activate = current is not None and not current["active"] and not job
        sample = None
        wait_for_sample = False
        if sample_mode and not navigation_reply:
            if not current:
                navigation_reply = "请先发“最近订单”选定客户，再发送色板和出图要求。"
            elif len(body.images) > 1:
                navigation_reply = "本次没有出图。请只发一张颜色样板。"
                wait_for_sample = True
            elif body.images:
                try:
                    sample = await run_in_threadpool(validated_jpeg, body.images[0])
                except HTTPException as exc:
                    navigation_reply = f"{exc.detail}。未使用旧色板，请重新发送一张。"
                    wait_for_sample = True
            elif pending and not activate and (same_order or pending["mode"] == sample_mode):
                sample = pending["image"]
            if stage_photo and sample:
                navigation_reply = (f"{weixin_orders.label(current)}\n已收到一张图片，想怎么用？\n"
                                    "可以说“按这张图生成效果图”“只参考颜色”“参考门扇款式”，或“按图录入”。"
                                    "图片暂存 5 分钟，未修改订单。")
                wait_for_sample = True
            elif current and not navigation_reply and not sample:
                customer = next((f["value"] for f in draft["fields"] if f["key"] == "dhdw"), "当前客户")
                target = weixin_effect.ORDERS.get(sample_mode, "正面效果图")
                navigation_reply = (f"{customer} · {target}\n请在 5 分钟内发一张颜色样板，收到后会先请你确认。"
                                    "只用于本次渲染，不修改订单色号。")
                wait_for_sample = True
        elif drawing == "confirm" and pending and not activate and not design:
            sample = pending["image"]
        data = None
        sheet = None
        sync_form = None
        proposal = None
        sheet_headers = {"Cache-Control": "no-store"}
        effect = None
        quote = None
        pending_price = (prior_revision and current and prior_revision["draft_id"] == current["id"]
                         and not job and quote_action and quote_action not in {"cancel", "confirm", "view"})
        if navigation_reply:
            reply = navigation_reply
        elif pending_price:
            reply = "修改稿与 ERP 原单不一致，暂未报价。请先按上条提示确认修改，或发「取消修改」后按原单报价。"
        elif quote_action:
            if not job and current and not second and (
                    (supplied_rate is not None and weixin_quote.same_preview(previous_quote, supplied_rate))
                    or (tool_action == "price" and quote_action == "ask" and result["tool"].get("unitPrice") is None
                        and not re.search(r"\d|[零〇一二两三四五六七八九十百千万]{2,}", body.text)
                        and weixin_quote.same_preview(previous_quote, None))):
                # Return the pending quotation, not a confirmation or a fresh saved quote.
                quote_action = "view"
            if quote_action in {"confirm", "view"} and "image/jpeg" not in request.headers.get("accept", ""):
                return {"reply": "请先更新微信接单插件，再获取报价单图片。"}
            if (brain.enabled() and current and not job and
                    (isinstance(quote_action, float) or quote_action in {"ask", "info", "view"} and
                     (not previous_quote or not previous_quote["quote_id"]))):
                with db() as con:
                    brain.stale(con, binding)
                    baseline = weixin_quote.editable_for(con, current, previous_quote)
                if isinstance(baseline, weixin_quote.Resume):
                    quote_action = weixin_quote.Resume(baseline.payload, quote_action) if isinstance(quote_action, float) else baseline
            quote = await weixin_quote.prepare(quote_action, previous_quote, draft if current else None,
                                               review_order, request.app.state, task_source(uid, current["id"]) if current else "")
            reply = quote.reply
            if second:
                _, other_draft, other_state = second
                report = await run_in_threadpool(review_order, other_draft)
                if report.required:
                    reply += "\n\n另一单出图还需核对：\n" + report.required
                else:
                    second_effect = await weixin_effect.prepare("effect", other_state, report.form, request.app.state)
                    reply += "\n\n" + second_effect.reply.replace("回复“确认”生成", "回复“确认生成效果图”")
                    if second_effect.offer:
                        reply += "\n要两项都做，请先完成报价，再确认出图。直接确认出图会切单并放弃未保存的试算。"
        elif menu:
            reply = (MENU + f"\n\n已绑定 ERP 账号：{account}\n接单指令：查询绑定、新单、查看草稿、生成线稿、生成效果图、查看效果图"
                     "\n只读咨询：AI：拉丝铜配什么拉手？咨询和订单对话分开。发“清空对话记忆”清除记忆和续办记录。"
                     "\n未完成报价可在 7 天内续办，重新核算后仍需确认。"
                     "\n跨单：给张三报价每平1500，再给李四出效果图。"
                     "\n出图：发参考图后说“按这张图生成效果图”，也可以先说用途再发图。"
                     "\n改图示例：修改效果图：铜色再深一点"
                     "\n切单：最近订单、切换到客户名。可直接发“生成客户名的报价单，单价1500”。"
                     "\n共享绘图：资料填齐自动同步。可发“查看客户名的订单”“生成客户名的报价”或“ERP #任务编号 生成线稿”。"
                     "\n改原单：先核对差异，可发「预览修改稿」。只有单独回复本次专用确认码指令才会写入并留记录。"
                     "\n报价示例：给这单报价，单价1000元/平方。核对后发“确认报价”，取图发“查看报价单”。"
                     "\n指定明细：门体每平1500，拉手和锁合计2000元一套，其他不报。"
                     "\n改报价：第2项单价改为100，数量改为2套。也可发“修改单樘明细”查看可改项目。"
                     "\n\n效果图订单：\n生成正面效果图订单\n生成反面效果图订单\n生成正面、反面效果图订单")
        elif new:
            reply = "已切换到新单。请发客户、门型和尺寸。"
        elif publish:
            if not current:
                reply = "没有当前草稿，请先发客户和门的要求。"
            elif draft.get("taskId") and (draft.get("erpVersion") or not draft.get("syncNote", "").startswith("任务同步失败")):
                reply = f"当前单已关联 ERP 任务 #{draft['taskId']}，未重复创建或修改。"
            elif draft["question"]:
                reply = "草稿尚未同步。\n" + draft["question"]
            else:
                report = await run_in_threadpool(review_order, draft)
                reply = report.required
                if not reply:
                    sync_form = report.form
                    reply = f"{sync_form['dhdw']} · {sync_form['door_type']}"
        elif drawing == "cancel" and not body.images:
            reply = "已取消本次确认，未开始渲染。" if pending or design_row or (state and state["offer"]) else "没有待确认的效果图请求，已提交的任务不会取消。"
        elif drawing:
            if body.images and not sample and not design:
                reply = "本次未出图。请先补充订单资料，再单独发送出图要求。"
            elif not current:
                reply = "暂无当前草稿，请发客户、门型和尺寸。"
            elif drawing == "check_order":
                reply = ("请先发“查看草稿”核对当前客户和门型，本次未出图。"
                         "若是当前单，请发“生成正面效果图订单”，也可指定反面或正反面。")
            elif "image/jpeg" not in request.headers.get("accept", ""):
                reply = "请先更新微信接单插件，再发送出图要求。"
            else:
                report = await run_in_threadpool(review_order, draft)
                reply = report.required
                if not reply and drawing != "sheet":
                    effect = await weixin_effect.prepare(drawing, state, report.form, request.app.state,
                                                         edit_text if drawing == "edit" else "", swatch=sample, tone=tone,
                                                         design=design, variant=variant)
                    reply, sheet = effect.reply, effect.image
                elif not reply:
                    try:
                        sheet = await run_in_threadpool(request.app.state.render_weixin_sheet, report.form)
                        if not sheet:
                            raise ValueError("empty sheet")
                        sync_form = report.form
                    except Exception:
                        raise HTTPException(503, "线稿生成失败，请在 ERP 核对尺寸和图框。草稿已保留。") from None
                    # A repeated message id must not reprint a different order, or store JPGs in receipts.
                    reply = "本条出图请求已处理。如未收到图片，请重新发送“生成线稿”。"
        elif view:
            reply = summary(draft) if current else "暂无当前草稿，请发客户、门型和尺寸。"
            if current and draft.get("erpVersion"):
                report = await run_in_threadpool(review_order, draft)
                if report.required:
                    reply += "\n" + report.required
        else:
            if switch and not result["fields"]:
                reply = "还没识别到新单参数，原草稿没有改动。请把客户和门的要求一起发来。"
            elif draft.get("taskId") and result["fields"] and not result.get("lookup"):
                if result.get("orderIntent") in ("new", "clarify"):
                    reply = "请核对是否另开新单。原单未修改。"
                else:
                    prior = prior_revision if prior_revision and current and prior_revision["draft_id"] == current["id"] else None
                    proposal, reply = await run_in_threadpool(revision.propose, request.app.state, draft, result, prior, review)
            else:
                data, reply, sync_form = await advance(body, draft, result)
                if data and tool_action == "resize":
                    item = result["fields"][0]
                    old = next(f["value"] for f in draft["fields"] if f["key"] == item["key"])
                    reply = f"{item['label']}：{old} → {item['value']} mm。\n" + reply
                if switch and data:
                    reply = ("已另开新草稿，上一单已保留。\n" if current else "已开新草稿。\n") + reply
        # Never hold a SQLite transaction during inference. Reject stale replies after unbind/delete.
        check_user(uid)
        now = int(time.time())
        with db() as con:
            changed = con.execute("UPDATE bindings SET revision=revision+1 WHERE generation=? AND revision=?",
                                  (generation, binding["revision"]))
            if not changed.rowcount:
                raise HTTPException(409, "绑定或草稿已变化，请重试")
            if not agent_turn and (selection or switch):
                con.execute("DELETE FROM agent_results WHERE generation=?", (generation,))
            if pending_price and not navigation_reply:
                con.execute("INSERT INTO receipts VALUES (?,?,?,?)", (generation, body.mid, now, reply))
                return {"reply": reply}
            con.execute("DELETE FROM order_revisions WHERE generation=?", (generation,))
            if job:
                brain.claim(con, generation, job, now)
            aside = (agent_turn and chat and not direct and context_draft is draft and result["tool"]["name"] == "chat"
                     and awaiting != "quoteDetail")
            # An unexecuted turn is not an answer. Keep only this order's original
            # price question, never an approval, and do not extend its expiry.
            still_waiting = (agent_turn and awaiting == "unitPrice" and same_order and context_draft is draft
                             and navigation_reply and not tool_action and not body.quoted
                             and (result.get("tool") or {}).get("name") == "clarify"
                             and not result["tool"].get("about"))
            if not job and not direct and not aside and not still_waiting:
                con.execute("DELETE FROM agent_slots WHERE generation=?", (generation,))
            if chat or (agent_turn and navigation_reply and not tool_action):
                if still_waiting and not chat:
                    reply += f"\n{weixin_orders.label(active)} 的报价仍在等门体每平方米单价。"
                if chat:
                    if direct or not agent_turn or context_draft is draft:
                        brain.remember(con, generation, scope, direct[1] if direct else utterance, reply)
                    if agent_turn and quote_context and active and result["tool"].get("about") == "quote_edit":
                        con.execute("INSERT INTO agent_slots VALUES (?,?,?,?,?)",
                                    (generation, active["id"], draft["turn"], "quoteDetail", now + 300))
                        con.execute("UPDATE quote_offers SET needs_edit=1 WHERE draft_id=? AND quote_id IS NULL",
                                    (active["id"],))
                        work.forget(con, active["id"])
                elif active:
                    # A failed revision must not leave a bare "confirm" authorizing the previous image.
                    con.execute("UPDATE effects SET offer='', expires=0 WHERE draft_id=?", (active["id"],))
                    if (context_draft is draft and result.get("tool") == {"name": "clarify"}
                            and awaiting != "quoteDetail"):
                        brain.remember(con, generation, scope, utterance, "这次请求未执行，不能视为已完成或授权。")
                con.execute("INSERT INTO receipts VALUES (?,?,?,?)", (generation, body.mid, now, reply))
                return {"reply": reply}
            if active and not job and not (quote and quote.row_options):
                con.execute("DELETE FROM quote_questions WHERE draft_id=?", (active["id"],))
            if second_effect and second_effect.offer:
                con.execute("INSERT OR REPLACE INTO paired_renders VALUES (?,?,?,?,?,?)", (
                    generation, current["id"], second[0]["id"], second[1]["turn"], second_effect.offer, now + 300))
            elif not job and paired and (not quote or activate or quote_action == "cancel" or second):
                con.execute("DELETE FROM paired_renders WHERE generation=?", (generation,))
            # One follow-up can resolve a name, never approve a price or replay another binding's request.
            if not job and not (view and not activate and not selection):
                con.execute("DELETE FROM quote_choices WHERE generation=?", (generation,))
            if specified and navigation_reply and selection and not selection.row and selection.command:
                offer_parts = weixin_quote_edit.specified_quote(selection.command)
                if offer_parts and not offer_parts.question:
                    current_id = active["id"] if active and active["id"][:8] in navigation_reply else ""
                    con.execute("INSERT INTO quote_choices VALUES (?,?,?,?)",
                                (generation, selection.command, current_id, now + 300))
                    rates = [f"门体 {offer_parts.rate:.9g} 元/㎡"] + [
                        f"{item['productName']} {item['unitPrice']:.9g} 元/套" for item in offer_parts.items]
                    reply += "\n仅计：" + "，".join(rates) + "。\n5 分钟内回复“#编号 试算”"
                    if current_id:
                        reply += "，或回复“按当前单试算”"
                    reply += "。"
                else:
                    reply += "\n" + weixin_quote_edit.ITEM_QUESTION
            # A sample belongs to one short-lived approval on this customer's draft.
            if active and pending:
                con.execute("DELETE FROM swatches WHERE draft_id=?", (active["id"],))
            if design_row:
                con.execute("DELETE FROM design_refs WHERE draft_id=?", (active["id"],))
            if design and (navigation_reply or (effect and effect.offer)):
                con.execute("INSERT OR REPLACE INTO design_refs VALUES (?,?,?)", (current["id"], design.serialize(), now + 300))
            if wait_for_sample or (sample and effect and effect.offer):
                con.execute("INSERT OR REPLACE INTO swatches VALUES (?,?,?,?)",
                            (current["id"], sample_mode, sample, now + 300))
                con.execute("DELETE FROM deliveries WHERE draft_id=?", (current["id"],))
            leaving = new or (switch and data)
            if leaving or activate:
                con.execute("UPDATE drafts SET active=0 WHERE generation=?", (generation,))
            if leaving or activate or data:
                con.execute("UPDATE retired_drafts SET active=0 WHERE generation=? AND active=1", (generation,))
            draft_id = current["id"] if current and not leaving else None
            if activate:
                selected = con.execute("UPDATE drafts SET active=1 WHERE id=? AND uid=? AND generation=?",
                                       (draft_id, uid, generation))
                if not selected.rowcount:
                    raise HTTPException(409, "所选订单已变化，请重新选择")
            if proposal:
                con.execute("INSERT INTO order_revisions VALUES (?,?,?,?,?,?,?)",
                            (generation, draft_id, *proposal, now + 300))
            if draft_id and quote:
                source = "erp:" + draft["erpVersion"] if draft.get("erpVersion") else task_source(uid, draft_id)
                quote = weixin_quote.commit(con, draft_id, previous_quote, quote_action, quote,
                                            now, request.app.state, source)
                if brain.enabled():
                    work.record(con, generation, draft_id, draft, quote, quote_action, now)
                if quote.needs_rate and not job:
                    con.execute("INSERT INTO agent_slots VALUES (?,?,?,?,?)",
                                (generation, draft_id, draft["turn"], "unitPrice", now + 3600))
                if not second:
                    reply = quote.reply
                sheet = quote.image
                if quote.offer and draft.get("syncNote") and not draft.get("erpVersion"):
                    # A fresh comparison succeeded, so the old synchronization warning is obsolete.
                    draft.pop("syncNote")
                    con.execute("UPDATE drafts SET content=? WHERE id=?", (json.dumps(draft), draft_id))
                if quote.quote_id:
                    sheet_headers["X-Door-Quote"] = str(quote.quote_id)
            elif draft_id and previous_quote and not job:
                # Confirmation belongs to one draft revision and one action, never a prior render offer.
                if data or not previous_quote["quote_id"]:
                    con.execute("DELETE FROM quote_offers WHERE draft_id=?", (draft_id,))
            # Consume an offer and claim its message ID in the same transaction.
            # Any intervening message invalidates it; edits detach older results.
            if draft_id and data:
                con.execute("DELETE FROM effects WHERE draft_id=?", (draft_id,))
            elif draft_id and effect and (effect.offer or effect.mode):
                ids = weixin_effect.task_ids(state)
                ids.update({job.side: job.task_id for job in effect.jobs})
                display = effect.mode or (state["display"] if state else "preview")
                task_start = now if effect.jobs else (state["started"] if state else 0)
                if effect.jobs:
                    # The old image is no longer the current edit base.
                    con.execute("DELETE FROM agent_outputs WHERE generation=? AND draft_id=? AND kind='render'",
                                (generation, draft_id))
                con.execute("INSERT OR REPLACE INTO effects "
                            "(draft_id,offer,expires,task_id,started,back_id,display) VALUES (?,?,?,?,?,?,?)", (
                    draft_id, effect.offer, now + 300 if effect.offer else 0,
                    ids["front"], task_start, ids["back"], display))
                if effect.jobs and body.auto_delivery:
                    ticket = secrets.token_hex(16)
                    sides = weixin_effect.SIDES[display]
                    con.execute("INSERT OR REPLACE INTO deliveries VALUES (?,?,?,?,?,?,?)", (
                        ticket, draft_id, display, ids["front"] if "front" in sides else "",
                        ids["back"] if "back" in sides else "", now + 1800, int(bool(job))))
                elif effect.image:
                    con.execute("DELETE FROM deliveries WHERE draft_id=? AND display=?", (draft_id, display))
            elif state and state["offer"] and not job:
                con.execute("UPDATE effects SET offer='', expires=0 WHERE draft_id=?", (draft_id,))
            if effect and effect.reply == weixin_effect.PENDING and con.execute(
                "SELECT 1 FROM deliveries WHERE draft_id=? AND display=?", (draft_id, state["display"])
            ).fetchone():
                reply = AUTO_PENDING
            # Publish only a validated form after checking the binding revision, never on a read.
            if publish and sync_form is not None:
                data = draft
            elif drawing == "sheet" and sheet is not None:
                if draft.get("taskId"):
                    sheet_headers.update({"X-Door-Task": draft["taskId"], "X-Door-Sync": "ok"})
                else:
                    data = draft
            if data:
                draft_id = secrets.token_hex(12) if switch or not draft_id else draft_id
                if web and publish and sync_form is not None and not data.get("taskId"):
                    task = request.app.state.create_assistant_task(sync_form)
                    data = weixin_tasks.snapshot(task, data["turn"] + 1)
                    reply = f"已创建绘图任务 #{task['id']}（{task['customer']}），未送审。"
                elif not web and (sync_form is not None or data.get("taskId")):
                    sync_drawing(request.app.state, uid, account, draft_id, data, sync_form)
                    if publish and data.get("taskId") and not data["syncNote"]:
                        reply += f"\n同事可发“查看{sync_form['dhdw']}的订单”或“ERP #{data['taskId']}”。"
                    if sheet is not None:
                        sheet_headers["X-Door-Task"] = data.get("taskId", "")
                        sheet_headers["X-Door-Sync"] = "check" if data["syncNote"] else "ok"
                con.execute("INSERT OR REPLACE INTO drafts VALUES (?,?,?,1,?,?)",
                            (draft_id, uid, generation, now, json.dumps(data, ensure_ascii=False)))
            if activate and sheet is None:
                if quote and quote.needs_rate and draft.get("erpVersion"):
                    # Use the reviewed dimensions from the pricing form, not the listing snapshot.
                    reply = f"已切换：ERP #{draft['taskId']} {reply}"
                else:
                    reply = f"已切换：{weixin_orders.label(current)}\n" + reply
            if view and draft_id and brain.enabled() and not job:
                suspended = work.entries(con, generation).get(draft_id)
                if suspended and suspended["payload"]:
                    reply += "\n这单有未保存的报价，可以继续上次试算。"
                elif suspended:
                    con.execute("INSERT OR REPLACE INTO agent_slots VALUES (?,?,?,?,?)",
                                (generation, draft_id, draft["turn"], "unitPrice", now + 3600))
                    reply += "\n这单的报价还差门体单价，每平方米报多少？"
            if draft_id and not navigation_reply and not menu:
                action = tool_action or ("price" if quote_action else drawing or ("open" if view else "intake"))
                con.execute("INSERT OR REPLACE INTO focus VALUES (?,?)", (draft_id, action))
            if (view or data) and drawing_status(data or draft):
                reply += "\n" + drawing_status(data or draft)
            elif not web and view and current and not draft["question"]:
                reply += "\n旧草稿尚未同步。核对后可发“同步到ERP”。"
            if sheet is not None and draft_id and brain.enabled():
                kind = "quote" if quote else "sheet" if drawing == "sheet" else "render"
                work.handoff(con, generation, draft_id, (data or draft)["turn"], kind)
            if brain.enabled() and draft_id and not navigation_reply and not menu:
                shared.publish(con, draft_id, select=not job)
            if not menu and not new and not job and not second and (data or drawing or quote or view or tool_action):
                memory = "已提出修改预览，原单尚未修改。" if proposal else reply
                if sheet is not None:
                    memory = ("已返回本单报价单图片。" if quote else
                              "已返回本单线稿图片。" if drawing == "sheet" else "已返回本单效果图。")
                elif effect and effect.jobs:
                    memory = "已提交渲染，是否返回结果以当前进度为准。"
                brain.remember(con, generation, draft_id or "", utterance, memory)
            if not web and not menu and sheet is None and needs_entry(con, generation, now):
                reply = f"西州 ERP（发“菜单”查看快捷入口）\n{ERP_HOME}\n\n" + reply
            if not web and draft_id and not (data or draft).get("erpVersion") and (view or menu or (data and not data["question"])):
                reply += f"\n\n核对本单\n{ERP_HOME}?wx={draft_id}"
            con.execute("INSERT INTO receipts VALUES (?,?,?,?)", (generation, body.mid, now, reply))
    if effect and effect.jobs:
        # Both task ids and the receipt must be durable before calling the provider.
        if ticket:
            weixin_effect.start(effect)
            return {"reply": AUTO_PENDING, "delivery": ticket}
        result = await weixin_effect.run(effect, started, ids, report.form, request.app.state)
        check_user(uid)
        with db() as con:
            if not con.execute(
                "SELECT 1 FROM bindings b JOIN drafts d ON d.generation=b.generation "
                "JOIN effects e ON e.draft_id=d.id WHERE b.generation=? AND (d.active=1 OR ?=1) AND d.id=? "
                "AND e.task_id=? AND e.back_id=? AND e.display=?",
                (generation, int(bool(job)), draft_id, ids["front"], ids["back"], effect.mode),
            ).fetchone():
                raise HTTPException(409, "绑定或当前订单已变化，未发送旧订单图片。")
            if result.image is not None and brain.enabled():
                work.handoff(con, generation, draft_id, draft["turn"], "render")
                shared.publish(con, draft_id)
        reply, sheet = result.reply, result.image
    if sheet is not None:
        return Response(sheet, media_type="image/jpeg", headers=sheet_headers)
    if destination and draft.get("erpVersion"):
        return {"reply": reply, "navigate": destination, "taskId": draft["taskId"]}
    return {"reply": reply}
