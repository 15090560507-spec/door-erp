"""Separate model connections, including the legacy single-connection upgrade."""
import base64
import io
import subprocess
import time
import wave
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from PIL import Image

ASR_URL = "https://api.deepseek.com/v1/tools/asr"
DEEPSEEK_BASES = {"https://api.deepseek.com", "https://api.deepseek.com/v1"}
VISION = {"visionModel": "model", "visionBaseUrl": "baseUrl",
          "visionEndpointPath": "endpointPath", "visionKey": "apiKey"}
WEIXIN = {"weixinModel": "model", "weixinBaseUrl": "baseUrl",
          "weixinEndpointPath": "endpointPath", "weixinKey": "apiKey"}
# Only the authenticated browser adapter sets this. The planner also runs in
# worker threads, so a process-wide mode flag would mix simultaneous requests.
assistant_page = ContextVar("assistant_page", default="")


def weixin_config(config):
    """Pick one complete connection. Never borrow a key or silently fall back across providers."""
    if assistant_page.get():
        return {dest: config.get(dest, "") for dest in WEIXIN.values()}
    if config.get("weixinMode") == "custom":
        cfg = {dest: config.get(src, "") for src, dest in WEIXIN.items()}
    else:
        cfg = {dest: config.get(dest, "") for dest in WEIXIN.values()}
    cfg["weixinThinking"] = config.get("weixinThinking", "auto")
    return cfg


def weixin_options(config):
    mode = config.get("weixinThinking")
    if config.get("baseUrl", "").strip().rstrip("/") in DEEPSEEK_BASES and mode in ("enabled", "disabled"):
        return {"thinking": {"type": mode}}
    return {}


def with_vision(config):
    config = dict(config or {})
    if "visionModel" not in config and config.get("model"):
        for target, source in VISION.items():
            config[target] = config.get(source, "")
        if config["baseUrl"].rstrip("/") in DEEPSEEK_BASES:
            config["visionModel"] = "deepseek-flash"
    return config


def vision_config(config):
    cfg = with_vision(config)
    return {**{dest: cfg.get(src, "") for src, dest in VISION.items()}, "prompt": cfg.get("prompt", "")}


def prepare_update(old, patch):
    legacy = "visionModel" not in old
    old = with_vision(old)
    patch = {k: v.strip() if isinstance(v, str) and k != "prompt" else v for k, v in patch.items()}
    for secret in ("apiKey", "visionKey", "speechKey", "weixinKey"):
        if not patch.get(secret):
            patch.pop(secret, None)
    merged = {**old, **patch}
    if old.get("apiKey") and "baseUrl" in patch and not patch.get("apiKey"):
        if urlsplit(old.get("baseUrl", "")).netloc != urlsplit(patch["baseUrl"]).netloc:
            raise HTTPException(400, "更换对话服务时，请同时填写对应的密钥")
    for kind, url_key in (("vision", "visionBaseUrl"), ("speech", "speechUrl"), ("weixin", "weixinBaseUrl")):
        secret = kind + "Key"
        url = merged.get(url_key, "")
        if patch.pop(kind + "UseChatKey", False):
            trusted = url == ASR_URL if kind == "speech" else url.rstrip("/") in DEEPSEEK_BASES
            if not trusted or merged.get("baseUrl", "").rstrip("/") not in DEEPSEEK_BASES or not merged.get("apiKey"):
                raise HTTPException(400, "仅 DeepSeek 官方接口可以复用已保存的对话密钥")
            patch[secret] = merged["apiKey"]
        elif old.get(secret) and url != old.get(url_key, "") and secret not in patch:
            raise HTTPException(400, "更换服务地址时，请同时填写对应的密钥")
    if merged.get("weixinMode") == "custom" and ("weixinMode" in patch or WEIXIN.keys() & patch.keys()):
        cfg = weixin_config({**old, **patch})
        if not all(cfg[k] for k in ("baseUrl", "model", "apiKey")):
            raise HTTPException(400, "请完整填写微信助手的服务地址、模型名和密钥")
    if merged.get("visionModel", "").lower() == "deepseek-v4-pro" and any(k in patch for k in VISION):
        raise HTTPException(400, "DeepSeek V4 Pro 不支持图片理解，请使用 deepseek-flash")
    if "speechModel" in patch and patch["speechModel"].lower() in {"deepseek-v4-pro", "deepseek-flash"}:
        raise HTTPException(400, "语音输入请使用 DeepSeek ASR，不是对话模型")
    # Freeze the previous visual connection before a chat-only change.
    if legacy and "visionModel" in old:
        patch = {**{k: old.get(k, "") for k in VISION}, **patch}
    return patch


def wav_bytes(pcm):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return buf.getvalue()


def asr_wav(audio):
    from imageio_ffmpeg import get_ffmpeg_exe
    # Decode at most one second beyond the limit to detect (not truncate) long recordings.
    try:
        pcm = subprocess.run(
            [get_ffmpeg_exe(), "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "pipe",
             "-i", "pipe:0", "-vn", "-ac", "1", "-ar", "16000", "-t", "121", "-f", "s16le", "pipe:1"],
            input=audio, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError, RuntimeError):
        raise HTTPException(400, "录音解码失败，请检查音频格式或分段上传") from None
    if not pcm or len(pcm) > 120 * 32000:
        raise HTTPException(400, "DeepSeek ASR 需要非空且不超过 120 秒的录音，请分段上传")
    return wav_bytes(pcm)


_session = ContextVar("model_session", default=None)


class _ModelSession:
    def __init__(self, stack):
        self.stack = stack
        self.clients = {}
        self.header_ms = None
        self.started = None

    async def on_response(self, response):
        # httpx invokes this after the headers, before reading the response body.
        self.header_ms = int((time.monotonic() - self.started) * 1000)


def model_header_ms():
    session = _session.get()
    return session.header_ms if session else None


@asynccontextmanager
async def model_session():
    """Reuse connections within one decision only, including across wait_for tasks."""
    async with AsyncExitStack() as stack:
        token = _session.set(_ModelSession(stack))
        try:
            yield
        finally:
            _session.reset(token)


@asynccontextmanager
async def _model_client(url, key):
    session = _session.get()
    if session is None:
        async with httpx.AsyncClient(timeout=100, follow_redirects=False) as client:
            yield client
        return
    session.header_ms = None
    session.started = time.monotonic()
    if (url, key) not in session.clients:
        session.clients[url, key] = await session.stack.enter_async_context(
            httpx.AsyncClient(timeout=httpx.Timeout(100, connect=8), follow_redirects=False,
                              event_hooks={"response": [session.on_response]}))
    client = session.clients[url, key]
    client.cookies.clear()
    yield client


async def request_model(url, key, **kwargs):
    try:
        async with _model_client(url, key) as client:
            response = await client.post(url, headers={"Authorization": "Bearer " + key}, **kwargs)
            response.raise_for_status()
            return response.json()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        hint = {401: "密钥无效或与服务地址不匹配", 403: "无调用权限", 429: "额度不足或请求过于频繁",
                413: "文件太大，请分段上传"}.get(status, "请核对模型、接口地址和输入格式")
        raise HTTPException(502, f"模型服务返回 {status}：{hint}") from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise HTTPException(502, "模型服务连接失败或响应格式异常，请检查配置后重试") from None


async def probe_model(kind, config):
    """Only use saved connections and synthetic data, never customer files."""
    base = config.get("baseUrl", "").rstrip("/")
    key = config.get("apiKey", "")
    model = config.get("model", "")
    method, kwargs = "POST", {}
    if kind == "image":
        method = "GET"
        url = base + ("/models" if base.endswith("/v1") else "/v1/models")
    elif kind == "speech":
        url, key, model = (config.get(k, "") for k in ("speechUrl", "speechKey", "speechModel"))
        kwargs["files"] = {"file": ("silence.wav", wav_bytes(bytes(32000)), "audio/wav")}
        if url != ASR_URL:
            kwargs["data"] = {"model": model, "language": "zh"}
    elif kind in ("vision", "chat"):
        url = base + "/" + (config.get("endpointPath") or "/chat/completions").lstrip("/")
        content = "请只回答 OK"
        if kind == "vision":
            buf = io.BytesIO()
            Image.new("RGB", (128, 128), "red").save(buf, format="PNG")
            uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
            content = [{"type": "text", "text": "只回答图片颜色"},
                       {"type": "image_url", "image_url": {"url": uri}}]
        kwargs["json"] = {"model": model, "messages": [{"role": "user", "content": content}], "max_tokens": 256}
        if base in DEEPSEEK_BASES:
            kwargs["json"]["thinking"] = {"type": "disabled"}
    else:
        raise HTTPException(400, "未知配置")
    if not key or not model or not url.startswith("https://"):
        raise HTTPException(400, "请先保存完整的 HTTPS 模型配置")
    try:
        async with httpx.AsyncClient(timeout=25, follow_redirects=False) as client:
            response = await client.request(method, url, headers={"Authorization": "Bearer " + key}, **kwargs)
            response.raise_for_status()
            result = response.json()
            if kind == "image":
                from rendering.catalog import parse_catalog
                names = {item["id"] for item in parse_catalog(result)}
                if config.get("apiType") == "openai_responses":
                    missing = [label for label, name in (("主模型", config.get("responseModel")), ("生图模型", model))
                               if name not in names]
                    status = "列表未找到" + "、".join(missing) if missing else "已找到主模型和生图模型"
                    return status + "，未验证生图工具，未生图"
                matches = model in names or (model == "image2" and "gpt-image-2" in names)
                return "模型列表中已找到该模型，未生图" if matches else "模型列表可访问，未找到该名称，未生图"
            if kind == "speech" and isinstance(result.get("text"), str):
                return "转写接口已响应静音样本"
            if kind in ("chat", "vision") and result["choices"][0]["message"]["content"].strip():
                return "图片请求已响应" if kind == "vision" else "对话请求已响应"
    except httpx.HTTPStatusError as exc:
        label = "模型列表（未生图）" if kind == "image" else "测试接口"
        raise HTTPException(502, f"{label}返回 {exc.response.status_code}，请核对地址和访问权限") from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, IndexError, TypeError, AttributeError):
        pass
    raise HTTPException(502, "连接超时或响应不兼容，请检查接口及模型名")
