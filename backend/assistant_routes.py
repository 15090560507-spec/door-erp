"""Authenticated ERP browser adapter for the shared order assistant."""
import base64
import json
import re
import secrets
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from ai_routing import assistant_page
import weixin_intake as engine


async def browser(response: Response, user=Depends(engine.entry)):
    response.headers["Cache-Control"] = "private, no-store"
    token = assistant_page.set("AI 企业助手")
    try:
        yield user["uid"]
    finally:
        assistant_page.reset(token)


router = APIRouter(prefix="/api/assistant")


class Cursor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stamp: str = Field(pattern=r"^[a-f0-9]{64}$")


class Turn(Cursor):
    mid: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,80}$")
    page: Literal["AI 企业助手", "任务总览", "图纸绘制", "图纸信息录入", "图纸初审", "图纸终审",
                  "报价系统", "效果渲染"] = "AI 企业助手"
    text: str = Field(default="", max_length=24000)
    images: list[str] = Field(default_factory=list, max_length=3)


def session(con, uid, expected=None, *, fresh=False):
    # Neither a browser-supplied user id nor a Weixin token is a session key.
    engine.check_user(uid)
    peer = engine.digest("browser:" + uid)
    created = con.execute("INSERT OR IGNORE INTO bindings VALUES (?,?,?,0)", (peer, uid, secrets.token_hex(16)))
    if created.rowcount:
        engine.shared.pull(con, uid, fresh=fresh)
    row = con.execute("SELECT * FROM bindings WHERE peer=? AND uid=?", (peer, uid)).fetchone()
    con.execute("""CREATE TABLE IF NOT EXISTS web_turns (
        generation TEXT, mid TEXT, created INTEGER, question TEXT, answer TEXT,
        PRIMARY KEY(generation,mid))""")
    con.execute("DELETE FROM web_turns WHERE created < ? OR generation NOT IN (SELECT generation FROM bindings)",
                (int(time.time()) - 3600,))
    stamp = engine.digest(f"{row['generation']}:{row['revision']}")
    if expected and not secrets.compare_digest(stamp, expected):
        raise HTTPException(409, "订单或对话已更新，请刷新核对后再操作。")
    return row, stamp


def current_order(con, generation):
    row = con.execute("SELECT * FROM drafts WHERE generation=? AND active=1", (generation,)).fetchone()
    if not row:
        return None
    data = json.loads(row["content"])
    values = engine.weixin_agent.fields(row)
    actions = []
    revision = engine.revision.pending(con, generation)
    _, effect, quote = engine.order_state(con, row)
    now = time.time()
    if revision:
        actions = ["预览修改稿", "取消修改"]
    elif not con.execute("SELECT 1 FROM agent_jobs WHERE generation=?", (generation,)).fetchone():
        if quote and not quote["quote_id"] and quote["expires"] > now and not quote["needs_edit"]:
            actions.append("确认报价")
        if effect and effect["offer"] and effect["expires"] > now:
            actions.append("确认生成效果图")
        if not data.get("taskId") and not data.get("question") and not actions:
            actions.append("同步到ERP")
    progress = engine.work.progress(con, generation, row)
    incoming = data.get("taskId") and con.execute(
        "SELECT 1 FROM hub.checkpoints WHERE uid=? AND task=? AND version=? AND web=0 AND selected=1",
        (row["uid"], data["taskId"], data.get("erpVersion"))).fetchone()
    return {"id": data.get("taskId", ""), "customer": values.get("dhdw", ""), "actions": actions,
            "fromWeixin": bool(incoming), "quoteStage": progress.get("quote", ""),
            "door": values.get("door_type", ""), "width": values.get("dw"), "height": values.get("dh"),
            "color": values.get("ys", ""), "handle": values.get("handle_size", ""),
            "project": values.get("gdmc", ""), "question": data.get("question", "")}


def snapshot(con, uid):
    row, stamp = session(con, uid)
    generation = row["generation"]
    turns = con.execute("SELECT mid,question,answer FROM web_turns WHERE generation=? ORDER BY rowid DESC LIMIT 8",
                        (generation,)).fetchall()
    tickets = con.execute("SELECT ticket FROM deliveries JOIN drafts ON id=draft_id WHERE generation=?",
                          (generation,)).fetchall()
    return {"stamp": stamp, "order": current_order(con, generation),
            "turns": [dict(t) for t in reversed(turns)], "deliveries": [t["ticket"] for t in tickets]}


@router.get("/state")
def state(uid=Depends(browser)):
    with engine.db() as con:
        return snapshot(con, uid)


@router.post("/reset")
async def reset(body: Cursor, uid=Depends(browser)):
    async with engine.peer_slot("browser:" + uid, polling=True):
        with engine.db() as con:
            row, _ = session(con, uid, body.stamp)
            for table in ("web_turns", "drafts", "retired_drafts", "agent_turns", "agent_results",
                          "agent_slots", "agent_work", "agent_outputs", "agent_jobs", "agent_plans",
                          "order_revisions", "quote_choices", "paired_renders", "cad_links", "receipts"):
                con.execute(f"DELETE FROM {table} WHERE generation=?", (row["generation"],))
            con.execute("DELETE FROM bindings WHERE uid=?", (uid,))
            # A blank conversation has no active customer. The user can still
            # retrieve their structured ERP work by explicitly choosing a task.
            session(con, uid, fresh=True)
        # Run the engine's orphan cleanup for linked files, pending quotes and swatches.
        return state(uid)


def browser_reply(reply):
    # The browser has its own access-controlled DXF handler; never send users
    # to the Weixin draft viewer or to a model-supplied URL.
    reply = reply.replace(engine.ERP_HOME + "?wx=dxf-", "CAD:")
    for old, new in (("本次微信绑定", "本次网页对话"), ("本微信", "本次对话"),
                     ("微信草稿", "助手草稿"), ("微信订单", "助手订单"),
                     ("微信已同步移除", "助手已同步移除"), ("微信报价", "助手报价"),
                     ("微信目前", "助手目前"), ("微信色板", "本次色板")):
        reply = reply.replace(old, new)
    return reply


def unpack(result):
    if isinstance(result, Response):
        quote_id = result.headers.get("X-Door-Quote")
        reply = f"报价单 #{quote_id}" if quote_id else "已返回图片"
        return reply, {"image": "data:image/jpeg;base64," + base64.b64encode(result.body).decode("ascii")}
    extra = {}
    if result.get("navigate"):
        extra["destination"] = {"page": result["navigate"], "id": result.get("taskId", "")}
    return browser_reply(result["reply"]), extra


def record(con, uid, generation, mid, question, answer):
    con.execute("INSERT INTO web_turns VALUES (?,?,?,?,?)", (generation, mid, int(time.time()), question, answer))
    con.execute("DELETE FROM web_turns WHERE generation=? AND rowid NOT IN "
                "(SELECT rowid FROM web_turns WHERE generation=? ORDER BY rowid DESC LIMIT 8)", (generation, generation))
    con.execute("UPDATE bindings SET revision=revision+1 WHERE generation=?", (generation,))
    return snapshot(con, uid)


@router.post("/message")
async def message(body: Turn, request: Request, uid=Depends(browser)):
    if not body.text.strip() and not body.images:
        raise HTTPException(422, "请填写需求或添加图片。")
    if "image/jpeg" not in request.headers.get("accept", ""):
        raise HTTPException(406, "请启用图片接收。")
    if sum(map(len, body.images)) > 14_000_000:
        raise HTTPException(413, "图片过大，请压缩后再发。")
    for image in body.images:
        await run_in_threadpool(engine.validated_jpeg, image)
    async with engine.peer_slot("browser:" + uid, polling=True):
        with engine.db() as con:
            row, _ = session(con, uid, body.stamp)
            generation = row["generation"]
            if con.execute("SELECT 1 FROM web_turns WHERE generation=? AND mid=?", (generation, body.mid)).fetchone():
                return snapshot(con, uid)
        msg = engine.Message(peer=row["peer"], mid=body.mid, text=body.text, images=body.images, auto_delivery=True)
        token = assistant_page.set(body.page)
        try:
            result = await engine.dispatch(msg, request, expected=row)
        finally:
            assistant_page.reset(token)
        answer, extra = unpack(result)
        with engine.db() as con:
            if session(con, uid)[0]["generation"] != generation:
                raise HTTPException(409, "对话已更换，请刷新后核对。")
            question = body.text.strip() + (f"（附 {len(body.images)} 张图片）" if body.images else "")
            return {**record(con, uid, generation, body.mid, question, answer), **extra}


@router.post("/delivery/{ticket}")
async def delivery(ticket: str, request: Request, uid=Depends(browser)):
    if not re.fullmatch("[0-9a-f]{32}", ticket):
        raise HTTPException(404, "无效的渲染任务。")
    async with engine.peer_slot("browser:" + uid, polling=True):
        with engine.db() as con:
            row, _ = session(con, uid)
        msg = engine.Message(peer=row["peer"], mid=ticket, delivery=ticket)
        result = await engine.dispatch(msg, request)
        if isinstance(result, dict) and result.get("status") in {"pending", "stale"}:
            return {"status": result["status"]}
        answer, extra = unpack(result)
        with engine.db() as con:
            return {**record(con, uid, row["generation"], "result:" + ticket, "", answer), **extra}


@router.get("/cad/{key}/{kind}")
def cad_file(key: str, kind: str, request: Request, uid=Depends(browser)):
    return engine.cad_delivery(key, kind, request, {"uid": uid})
