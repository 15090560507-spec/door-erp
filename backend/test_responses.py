import asyncio
import base64
from unittest.mock import Mock

import httpx
import pytest
from fastapi import HTTPException

from rendering.catalog import check_config, discover_models
from rendering.models import ModelDiscovery, RenderModelConfigCreate
from rendering.providers.base import RenderProviderRequest, ProviderError
from rendering.providers.factory import get_provider
from rendering.providers.responses import _tool_size


@pytest.mark.parametrize("size", ["4096x4096", "4096x2304", "2736x4096", "1024x440", "576x1024", "2048x2048"])
def test_tool_sizes(size):
    w, h = map(int, _tool_size(size).split("x"))
    assert not w % 16 and not h % 16 and max(w, h) <= 3840
    assert 655360 <= w * h <= 8294400
    a, b = map(int, size.split("x"))
    assert abs((w / h) / (a / b) - 1) < .03


def config():
    return RenderModelConfigCreate(name="sample", model="image-test", responseModel="main-test",
                                   baseUrl="https://example.test/v1", apiKey="test-only",
                                   endpoint="/responses", apiType="openai_responses").model_dump()


def test_discovery_does_not_redirect_or_expose_key(monkeypatch):
    calls = []

    async def get(client, url, headers):
        calls.append(url)
        assert not client.follow_redirects
        assert headers["Authorization"] == "Bearer test-only"
        return httpx.Response(200, request=httpx.Request("GET", url), json={"data": [
            {"id": "main-test", "supported_endpoints": ["/v1/responses"], "private": "test-only"},
            {"id": "image-test"}]})

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    saved = config()
    query = ModelDiscovery(baseUrl=saved["baseUrl"])
    assert asyncio.run(discover_models(query, saved)) == {"models": [
        {"id": "main-test", "endpoints": ["/responses"]}, {"id": "image-test", "endpoints": []}]}
    query.baseUrl = "https://other.test"
    with pytest.raises(HTTPException):
        asyncio.run(discover_models(query, saved))
    assert calls == ["https://example.test/v1/models"]


def test_validation():
    c = config()
    check_config(c)
    for patch in ({"responseModel": ""}, {"responseModel": c["model"]}, {"provider": "volcengine_ark"},
                  {"endpoint": "/images/edits"}, {"endpoint": "https://other.test/responses"},
                  {"apiKey": "", "baseUrl": "https://other.test"}):
        with pytest.raises(HTTPException):
            check_config({**c, **patch}, {**c, "hasApiKey": True})


@pytest.mark.parametrize("base,path", [("https://example.test/v1", "/v1/responses"),
                                       ("https://example.test", "/responses")])
def test_ordered_images_and_tool_output_only(tmp_path, monkeypatch, base, path):
    files = []
    for name in ("line", "last", "color", "handle"):
        file = tmp_path / name
        file.write_bytes(name.encode())
        files.append({"filePath": str(file)})
    request = RenderProviderRequest({**config(), "baseUrl": base, "endpoint": path}, "拉手换色", "2k", 1,
                                    files[0], files[1], files[2:], [], True)
    url = "https://example.test/v1/responses"
    output = [{"type": "message", "image_url": "https://wrong.test/image.png"},
              {"type": "image_generation_call", "result": "aW1hZ2U="}]
    post = Mock(return_value=httpx.Response(200, request=httpx.Request("POST", url), json={"output": output}))
    monkeypatch.setattr(httpx, "post", post)
    provider = get_provider(request.config["provider"])
    assert provider.render(request)["images"][0]["src"] == "data:image/png;base64,aW1hZ2U="
    assert post.call_args.args == (url,)
    body = post.call_args.kwargs["json"]
    assert body["model"] == "main-test" and body["tools"][0]["model"] == "image-test"
    assert not body["store"] and not post.call_args.kwargs["follow_redirects"]
    content = body["input"][0]["content"]
    assert content[0]["text"] == "拉手换色"
    assert [base64.b64decode(i["image_url"].split(",")[1]) for i in content[1:]] == [b"line", b"last", b"color", b"handle"]
    post.return_value = httpx.Response(200, request=httpx.Request("POST", url), json={"output": output[:1]})
    with pytest.raises(ProviderError, match="image_generation"):
        provider.render(request)
    post.return_value = httpx.Response(401, request=httpx.Request("POST", url), text="test-only")
    with pytest.raises(ProviderError, match="401") as error:
        provider.render(request)
    assert "test-only" not in str(error.value) and post.call_count == 3
    output.append({"type": "message", "content": [{"type": "output_text", "text": "已调整拉手"}]})
    post.side_effect = [httpx.Response(200, request=httpx.Request("POST", url), json={"output": output}),
                        httpx.ReadTimeout("timeout")]
    request.count = 2
    request.prompt = "生成2张不同风格的2k效果图"
    partial = provider.render(request)
    assert post.call_count == 5 and len(partial["images"]) == 1 and partial["warning"]
    for index, call in enumerate(post.call_args_list[-2:], 1):
        parts = call.kwargs["json"]["input"][0]["content"]
        assert f"仅生成第 {index} 版" in parts[0]["text"]
        assert parts[1:] == content[1:]
    assert partial["images"][0]["caption"] == "已调整拉手"
