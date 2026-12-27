"""Question turns are private to the current user, separate from shared renders."""
import base64
import uuid

from fastapi import HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

from ai_routing import DEEPSEEK_BASES, request_model, vision_config
from quote_routes import _normalize_ai_model, ai_config_db
from reference_pattern_service import MAX_UPLOAD, prepare_image
from .database import render_db, utc_now_iso


def _picture(source: bytes | str) -> dict:
    try:
        if isinstance(source, str):
            with open(source, "rb") as handle:
                source = handle.read(MAX_UPLOAD + 1)
        jpeg = prepare_image(source)
    except OSError:
        raise HTTPException(409, "图片已失效，请重新选择") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    uri = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
    return {"type": "image_url", "image_url": {"url": uri}}


async def _visual_content(question, task, index, pictures, uploads):
    if not 1 <= len(pictures) <= 8 or pictures.count("upload") != len(uploads):
        raise HTTPException(400, "看图问答需要 1 至 8 张图片，请检查附件")
    content = []
    incoming = iter(uploads)
    files = task.get("files") or []
    for number, ref in enumerate(pictures, 1):
        # Resolve only server-owned records. Never open a path or URL from the form.
        kind, _, key = ref.partition(":")
        if kind == "upload":
            source = await next(incoming).read(MAX_UPLOAD + 1)
            label = "上传图片"
        else:
            item = None
            if kind == "result" and 0 <= index < len(task.get("images") or []):
                item, label = task["images"][index], "当前选中的效果图"
            elif kind == "line":
                item = next((f for f in files if f.get("role") == "line_art"), None)
                label = "原线稿"
            elif kind == "asset":
                item = render_db.get_asset(key)
                label = "素材 " + str((item or {}).get("name", ""))
            elif kind == "stored":
                item = next((f for f in files if f.get("id") == key and f.get("role") in
                             ("component_reference", "temp_asset", "style_reference")), None)
                label = "参考图"
            source = (item or {}).get("filePath")
            if not source:
                raise HTTPException(409, "所选图片不可用，请重新选择")
        content.append({"type": "text", "text": f"图{number}：{label}"})
        content.append(await run_in_threadpool(_picture, source))
    content.append({"type": "text", "text": question})
    return content


async def ask(uid: str, question: str, mode: str, thread_id: str, task_id: str, index: int,
              pictures: list[str], uploads: list[UploadFile]) -> dict:
    question = question.strip()
    if not question or len(question) > 4000 or mode not in ("text", "vision"):
        raise HTTPException(400, "请输入 1 至 4000 字的问题并选择问答方式")
    visual = mode == "vision"
    if not visual and (pictures or uploads):
        raise HTTPException(400, "普通问答不接收图片")

    task = render_db.get_task(task_id) if task_id else {}
    if task_id and (not task or ((task.get("chat") or {}).get("threadId") or task_id) != thread_id):
        raise HTTPException(409, "所选渲染记录与当前对话不符")
    history = render_db.list_answers(uid, thread_id) if thread_id else []
    if thread_id and not task and not history:
        raise HTTPException(404, "对话不存在，请新建对话")

    config = ai_config_db.get()
    if visual:
        config = vision_config(config)
    section = "图片理解" if visual else "对话"
    base, key, model = (str(config.get(k) or "").strip() for k in ("baseUrl", "apiKey", "model"))
    if not base or not key or not model:
        raise HTTPException(400, f"请管理员先在「模型配置」中配置「{section}」模型")

    prompt = ("你是门业 ERP 的问答助手。直接回答用户的问题，也可以解答通用问题、计算、提供设计建议。"
              "本轮只用文字回答，不能生成图片或操作 ERP，不要声称已执行操作。"
              "没有图片时不要假装看到图片。看图时区分原线稿、选中的效果图和参考素材，不确定的细节请说明。")
    messages = [{"role": "system", "content": prompt}]
    for item in history[-6:]:
        messages.extend([{"role": "user", "content": item["question"][:1200]},
                         {"role": "assistant", "content": item["answer"][:2000]}])
    instruction = (task.get("chat") or {}).get("message")
    context = f"当前选中版本的渲染要求（仅作背景）：{instruction[:1200]}\n本轮问题：" if instruction else ""
    content = context + question
    if visual:
        content = await _visual_content(content, task, index, pictures, uploads)
    messages.append({"role": "user", "content": content})
    payload = {"model": _normalize_ai_model(model), "messages": messages, "max_tokens": 3000}
    if base.rstrip("/") in DEEPSEEK_BASES:
        payload["thinking"] = {"type": "disabled"}
    url = base.rstrip("/") + "/" + (config.get("endpointPath") or "/chat/completions").strip().lstrip("/")
    data = await request_model(url, key, json=payload)
    try:
        answer = data["choices"][0]["message"]["content"]
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError
    except (KeyError, IndexError, TypeError, ValueError):
        raise HTTPException(502, f"「{section}」没有返回文字，请检查模型配置") from None
    return render_db.save_answer(uid, {
        "id": uuid.uuid4().hex, "threadId": thread_id or uuid.uuid4().hex,
        "question": question, "answer": answer.strip(), "model": model,
        "taskId": task_id, "imageIndex": index, "imageCount": len(pictures),
        "createdAt": utc_now_iso(),
    })
