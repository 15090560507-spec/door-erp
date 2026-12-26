"""Private Weixin draft inbox. The gateway cannot submit orders or read ERP tasks."""
import asyncio
import hashlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from auth import ENTRY_ROLES, require_roles, user_db
from config import DATA_DIR
from door_intake import CLARIFICATIONS, FIELDS, Intake, extract

router = APIRouter(prefix="/api/door-intake/weixin")
entry = require_roles(*ENTRY_ROLES)
DATABASE = Path(DATA_DIR) / "weixin_intake.db"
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
locks = [asyncio.Lock() for _ in range(32)]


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
    con = sqlite3.connect(DATABASE)
    con.row_factory = sqlite3.Row
    try:
        with con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS codes (uid TEXT PRIMARY KEY, digest TEXT UNIQUE, expires INTEGER);
                CREATE TABLE IF NOT EXISTS bindings (peer TEXT PRIMARY KEY, uid TEXT UNIQUE, generation TEXT, revision INTEGER);
                CREATE TABLE IF NOT EXISTS drafts (id TEXT PRIMARY KEY, uid TEXT, generation TEXT, active INTEGER,
                    updated INTEGER, content TEXT);
                CREATE INDEX IF NOT EXISTS inbox ON drafts(uid,updated);
                CREATE TABLE IF NOT EXISTS receipts (generation TEXT, mid TEXT, created INTEGER, reply TEXT,
                    PRIMARY KEY(generation,mid));
            """)
            con.execute("BEGIN IMMEDIATE")
            cutoff = int(time.time()) - RETENTION
            con.execute("DELETE FROM drafts WHERE updated < ?", (cutoff,))
            con.execute("DELETE FROM receipts WHERE created < ?", (cutoff,))
            con.execute("DELETE FROM codes WHERE expires <= ?", (int(time.time()),))
            yield con
    finally:
        con.close()


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def check_user(uid):
    if user_db.load_all_users().get(uid, {}).get("role") not in ENTRY_ROLES:
        raise HTTPException(403, "绑定账号没有录入权限")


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
        con.execute("DELETE FROM codes WHERE uid=?", (user["uid"],))
        con.execute("DELETE FROM bindings WHERE uid=?", (user["uid"],))
    return {"ok": True}


@router.get("/drafts")
def inbox(user=Depends(entry)):
    with db() as con:
        bound = con.execute("SELECT 1 FROM bindings WHERE uid=?", (user["uid"],)).fetchone()
        rows = con.execute("SELECT * FROM drafts WHERE uid=? ORDER BY updated DESC, rowid DESC", (user["uid"],))
        items = []
        for row in rows:
            content = json.loads(row["content"])
            values = {f["key"]: f["value"] for f in content["fields"]}
            items.append({"id": row["id"], "updated": row["updated"], "title": " · ".join(
                str(values[k]) for k in ("dhdw", "door_type", "ys") if k in values) or "待补充客户",
                "question": content["question"]})
    return {"enabled": enabled(), "bound": bool(bound), "items": items}


@router.get("/drafts/{draft_id}")
def read_draft(draft_id: str, user=Depends(entry)):
    with db() as con:
        row = con.execute("SELECT content FROM drafts WHERE uid=? AND id=?", (user["uid"], draft_id)).fetchone()
        if not row:
            raise HTTPException(404, "草稿不存在或已过期")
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


def bind(con, peer, code):
    row = con.execute("SELECT uid FROM codes WHERE digest=?", (digest(code.upper()),)).fetchone()
    if not row:
        return "绑定码无效或已过期，请在 ERP 重新生成。"
    check_user(row["uid"])
    con.execute("INSERT INTO bindings VALUES (?,?,?,0)", (peer, row["uid"], secrets.token_hex(16)))
    con.execute("DELETE FROM codes WHERE uid=?", (row["uid"],))
    return "已绑定。请发客户、门型和尺寸。切换订单请先发“新单”，查看当前进度可发“查看草稿”。\n\n" + MENU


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
}


class Review(NamedTuple):
    required: str
    note: str
    new_keys: list[str]
    form: dict


def review(fields, questions, asked=()):
    patch = {f["key"]: f["value"] for f in fields}
    try:
        result = subprocess.run(["node", str(RULES)], input=json.dumps({"patch": patch}),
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


def describe(fields):
    def show(value):
        return ("是" if value else "否") if isinstance(value, bool) else str(value)
    return "，".join(f"{f['label']}：{show(f['value'])}" for f in fields)


def summary(draft):
    return (describe(draft["fields"]) or "尚未识别到明确参数。") + "\n" + (
        draft["question"] or "必填项已齐。可单独发“生成线稿”查看订货单，或在 ERP 的微信草稿中核对。尚未正式提交。")


async def advance(body, draft):
    fields = {f["key"]: f for f in draft["fields"]}
    context = {"known": {k: f["value"] for k, f in fields.items()},
               "question": draft.get("last_prompt", draft["question"]), "history": draft["text"][-1500:]}
    result = await extract(Intake(text=body.text, images=body.images, context=json.dumps(context, ensure_ascii=False)))
    updates = {f["key"]: f for f in result["fields"]}
    if "dhdw" in updates and "dhdw" in fields and updates["dhdw"]["value"] != fields["dhdw"]["value"]:
        return None, "客户与当前草稿不同，本条未合并。请先单独发“新单”，再发新客户的要求。"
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
        return None, "草稿原文已超过 24000 字，本条未保存，请到 ERP 核对。"
    # Track prompts separately from confirmed values. Optional fields never block review.
    asked = draft.get("asked_optional", [])
    report = await run_in_threadpool(review, list(fields.values()), result["questions"], asked)
    question, note, new_keys = report.required, report.note, report.new_keys
    prompt = "\n\n".join(filter(None, (question, note)))
    data = {"fields": list(fields.values()), "questions": result["questions"],
            "asked_optional": asked + new_keys, "last_prompt": prompt,
            "text": text, "turn": turn, "question": question}
    if not question:
        return data, "\n\n".join(filter(None, (summary(data), note)))
    return data, (describe(updates.values()) or "本轮没有识别到新参数。") + "\n" + prompt


@router.post("/message", dependencies=[Depends(gateway)])
async def receive(body: Message, request: Request):
    body.text = body.text.strip()
    menu = not body.images and body.text.upper().strip("。！! ") in {"菜单", "你好", "您好", "ERP", "打开ERP", "网址"}
    if body.text == "接单状态" and not body.images:
        await run_in_threadpool(review, [], [])
        return {"reply": "西州 ERP 接单服务已连接，表单规则可用。"}
    async with locks[int(body.peer[:2], 16) % len(locks)]:
        with db() as con:
            binding = con.execute("SELECT * FROM bindings WHERE peer=?", (body.peer,)).fetchone()
            code = re.fullmatch(r"绑定\s*([0-9a-fA-F]{12})", body.text)
            if not binding:
                if code:
                    return {"reply": bind(con, body.peer, code[1])}
                return {"reply": "请先在 ERP 的微信草稿中生成绑定码并发送绑定指令。\n" +
                        (MENU if menu else ERP_HOME + "?wx=drafts")}
            if body.text.startswith("绑定"):
                return {"reply": "此微信已有绑定。更换账号前请先在原 ERP 账号解除绑定。"}
            uid, generation = binding["uid"], binding["generation"]
            check_user(uid)
            receipt = con.execute("SELECT reply FROM receipts WHERE generation=? AND mid=?", (generation, body.mid)).fetchone()
            if receipt:
                return {"reply": receipt["reply"]}
            current = con.execute("SELECT * FROM drafts WHERE generation=? AND active=1", (generation,)).fetchone()
            draft = json.loads(current["content"]) if current else {"fields": [], "text": "", "question": "", "turn": 0}
        new = body.text == "新单" and not body.images
        view = body.text == "查看草稿" and not body.images
        data = None
        sheet = None
        if menu:
            reply = MENU + "\n\n接单指令：新单、查看草稿、生成线稿"
        elif new:
            reply = "已切换到新单。请发客户、门型和尺寸。"
        elif body.text in {"生成线稿", "生成线稿图", "重新生成线稿"}:
            if body.images:
                reply = "请先补充订单资料，再单独发送“生成线稿”。"
            elif not current:
                reply = "暂无当前草稿，请发客户、门型和尺寸。"
            elif "image/jpeg" not in request.headers.get("accept", ""):
                reply = "请先更新微信接单插件，再发送“生成线稿”。"
            else:
                report = await run_in_threadpool(review, draft["fields"], draft.get("questions", []))
                reply = report.required
                if not reply:
                    try:
                        sheet = await run_in_threadpool(request.app.state.render_weixin_sheet, report.form)
                    except Exception:
                        raise HTTPException(503, "线稿生成失败，请在 ERP 核对尺寸和图框。草稿已保留。") from None
                    # A repeated message id must not reprint a different order, or store JPGs in receipts.
                    reply = "本条出图请求已处理。如未收到图片，请重新发送“生成线稿”。"
        elif view:
            reply = summary(draft) if current else "暂无当前草稿，请发客户、门型和尺寸。"
        else:
            data, reply = await advance(body, draft)
        # Never hold a SQLite transaction during inference. Reject stale replies after unbind/delete.
        check_user(uid)
        now = int(time.time())
        with db() as con:
            changed = con.execute("UPDATE bindings SET revision=revision+1 WHERE generation=? AND revision=?",
                                  (generation, binding["revision"]))
            if not changed.rowcount:
                raise HTTPException(409, "绑定或草稿已变化，请重试")
            if new:
                con.execute("UPDATE drafts SET active=0 WHERE generation=?", (generation,))
            draft_id = current["id"] if current else None
            if data:
                draft_id = draft_id or secrets.token_hex(12)
                con.execute("INSERT OR REPLACE INTO drafts VALUES (?,?,?,1,?,?)",
                            (draft_id, uid, generation, now, json.dumps(data, ensure_ascii=False)))
            if not menu and sheet is None and needs_entry(con, generation, now):
                reply = f"西州 ERP（发“菜单”查看快捷入口）\n{ERP_HOME}\n\n" + reply
            if draft_id and (view or menu or (data and not data["question"])):
                reply += f"\n\n核对本单\n{ERP_HOME}?wx={draft_id}"
            con.execute("INSERT INTO receipts VALUES (?,?,?,?)", (generation, body.mid, now, reply))
        if sheet is not None:
            return Response(sheet, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
        return {"reply": reply}
