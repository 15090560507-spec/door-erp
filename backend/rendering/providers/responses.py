"""Responses uses a main model and a separate image tool, not Images multipart."""
import math

import httpx

from .base import ProviderError, auth_headers, normalize_images, read_data_url


def _tool_size(size):
    width, height = (int(n) for n in size.split("x"))
    if min(width, height) <= 0 or max(width, height) > 3 * min(width, height):
        raise ProviderError("图片宽高比应在 1:3 到 3:1 之间", 400, "config_error")
    # Fit 1K through 4K presets to the tool's pixel budget on a 16px grid.
    scale = min(3840 / max(width, height), math.sqrt(8294400 / (width * height)))
    scale = min(scale, max(1, math.sqrt(655360 / (width * height))))
    snap = math.floor if scale < 1 else math.ceil
    w, h = (snap(n * scale / 16) * 16 for n in (width, height))
    return f"{min(w, h * 3)}x{min(h, w * 3)}"


def render_responses(request, url, timeout, prompt, size):
    main = (request.config.get("responseModel") or "").strip()
    image = (request.config.get("model") or "").strip()
    if not main or not image or main == image or main.startswith("gpt-image-"):
        raise ProviderError("请分别配置 Responses 主模型和生图模型", 400, "config_error")
    content = [{"type": "input_text", "text": prompt}]
    for file in [request.line_art, *request.all_references]:
        content.append({"type": "input_image", "image_url": read_data_url(file)})
    size = _tool_size(size)
    body = {
        "model": main, "store": False, "parallel_tool_calls": False,
        "input": [{"role": "user", "content": content}],
        "tools": [{"type": "image_generation", "model": image, "size": size}],
        "tool_choice": {"type": "image_generation"},
    }
    images = []
    # The tool has no n parameter. Issue one call per explicitly requested image;
    # never retry or fall back to a different paid endpoint.
    for index in range(request.count):
        if request.count > 1:
            direction = "简洁柔和、哑光细腻" if index == 0 else "明暗层次鲜明、金属质感突出"
            version = (
                f"\n本次仅生成第 {index + 1} 版，单独一张，不拼图。优先执行用户指定的对应方案。"
                f"仅当用户要求不同风格且未指定具体风格时，此版采用{direction}的表现手法。"
            )
            parts = [{"type": "input_text", "text": prompt + version}, *content[1:]]
            body = {**body, "input": [{"role": "user", "content": parts}]}
        try:
            images.append(_generate(url, body, request.config["apiKey"], timeout))
        except ProviderError as exc:
            if not images:
                raise
            return {"images": images, "warning": "部分图片未生成，已保留成功版本。" + exc.message}
    return {"images": images}


def _generate(url, body, key, timeout):
    try:
        response = httpx.post(url, json=body, headers=auth_headers(key),
                              timeout=timeout, follow_redirects=False)
        response.raise_for_status()
        result = response.json()
    except httpx.HTTPStatusError as exc:
        raise ProviderError(f"Responses 返回 HTTP {exc.response.status_code}，请核对密钥、路径和生图工具权限",
                            error_type="upstream_http_error") from None
    except (httpx.HTTPError, ValueError, httpx.InvalidURL):
        raise ProviderError("Responses 请求失败或未返回 JSON，请先核对上游记录，避免重复扣费",
                            error_type="request_error") from None
    output = result.get("output") if isinstance(result, dict) else None
    # Never treat an echoed input image or a URL in a text answer as the result.
    calls = [item for item in output if isinstance(item, dict) and item.get("type") == "image_generation_call"
             and item.get("status", "completed") == "completed" and isinstance(item.get("result"), str)
             and item["result"].strip()] if isinstance(output, list) else []
    if not calls:
        raise ProviderError("Responses 未返回图片，请确认主模型支持 image_generation 工具及所选生图模型",
                            error_type="empty_result")
    generated = normalize_images({"b64_json": calls[0]["result"]})[0]
    text = [part["text"] for msg in output if isinstance(msg, dict) and msg.get("type") == "message"
            and isinstance(msg.get("content"), list) for part in msg["content"] if isinstance(part, dict)
            and part.get("type") == "output_text" and isinstance(part.get("text"), str)]
    if text:
        generated["caption"] = "\n".join(text).strip()[:1500]
    return generated
