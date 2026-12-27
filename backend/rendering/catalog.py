"""Non-generating, read-only discovery for OpenAI-compatible image services."""
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from .providers.base import openai_join_url


def check_config(config, old=None):
    base = config["baseUrl"].strip().rstrip("/")
    endpoint = config["endpoint"].strip()
    if old and old.get("hasApiKey") and not config.get("apiKey", "").strip():
        if base != old["baseUrl"].strip().rstrip("/"):
            raise HTTPException(400, "更换 Base URL 时请重新填写对应的 API Key")
    if "://" in endpoint or endpoint.startswith("//"):
        raise HTTPException(400, "接口路径请填写相对路径，例如 /images/edits")
    if config["apiType"] == "openai_responses":
        if config["provider"] not in ("image2_proxy", "openai_compatible", "openai"):
            raise HTTPException(400, "Responses 需要 OpenAI 兼容服务商")
        if not base.startswith("https://") or endpoint not in ("/responses", "/v1/responses"):
            raise HTTPException(400, "Responses 请使用 HTTPS 地址及 /responses 接口路径")
        main = config.get("responseModel", "").strip()
        image = config["model"].strip()
        if not main or not image or image == main or main.startswith("gpt-image-"):
            raise HTTPException(400, "请分别填写 Responses 主模型和生图模型")
    elif endpoint.rstrip("/").endswith("/responses"):
        raise HTTPException(400, "使用 /responses 路径时请选择 OpenAI Responses 接口")


def parse_catalog(payload):
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise HTTPException(502, "服务商未返回兼容的模型列表，请手动填写模型名")
    models = []
    for entry in data:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"]:
            continue
        endpoints = set()
        for field in ("supported_endpoint_types", "supported_endpoints", "endpoints"):
            values = entry.get(field)
            if isinstance(values, list):
                for value in values:
                    path = str(value).strip("/").removeprefix("v1/")
                    if path in ("responses", "images/edits", "images/generations"):
                        endpoints.add("/" + path)
        models.append({"id": entry["id"], "endpoints": sorted(endpoints)})
    return models


async def discover_models(data, saved=None):
    base = data.baseUrl.strip().rstrip("/")
    key = data.apiKey.strip()
    if not key and saved and base == saved["baseUrl"].strip().rstrip("/"):
        key = saved.get("apiKey", "")
    if not key:
        raise HTTPException(400, "请填写该地址对应的 API Key")
    try:
        parts = urlsplit(base)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.query or parts.fragment:
            raise HTTPException(400, "请填写有效的 HTTPS Base URL")
        async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
            response = await client.get(openai_join_url(base, "/v1/models"), headers={"Authorization": "Bearer " + key})
            response.raise_for_status()
            return {"models": parse_catalog(response.json())}
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f"模型列表返回 HTTP {exc.response.status_code}，请核对地址和权限，或手动填写") from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise HTTPException(502, "模型列表不可用，请检查地址或手动填写") from None
