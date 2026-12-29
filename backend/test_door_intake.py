"""Exercise AI review endpoints without sending any data outside the test process."""
import base64
import io
import json
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
import door_intake
import quote_routes
from quote_database import AiConfigManager


@pytest.fixture
def intake(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(door_intake.router)
    app.include_router(quote_routes.quote_router)
    config = AiConfigManager(str(tmp_path / "config.json"))
    config.update({"baseUrl": "https://example.invalid/v1", "apiKey": "quote-secret", "model": "text-model",
                   "speechUrl": "https://speech.invalid/audio/transcriptions",
                   "speechModel": "asr", "speechKey": "speech-secret"})
    for mod in (quote_routes, door_intake):
        monkeypatch.setattr(mod, "ai_config_db", config)
    user = {"uid": "B", "role": "绘图员"}
    app.dependency_overrides[auth.get_current_user] = lambda: user
    provider = AsyncMock()
    monkeypatch.setattr(door_intake, "request_model", provider)
    return TestClient(app), user, provider, config

def test_upgrade_and_isolated_keys(intake):
    from ai_routing import ASR_URL
    client, user, _, config = intake
    user.update(uid="A")
    root = "/api/ai-config"
    config.update({"baseUrl": "https://api.deepseek.com", "model": "deepseek-v4-pro", "prompt": "只按总宽报价"})
    result = client.get(root)
    assert "secret" not in result.text
    assert result.json()["config"]["visionModel"] == "deepseek-flash"
    for change in [{"baseUrl": "https://other.invalid", "apiKey": ""},
                   {"visionModel": "deepseek-v4-pro"}, {"visionBaseUrl": "https://other.invalid", "visionKey": ""},
                   {"speechUrl": "https://other.invalid", "speechUseChatKey": True},
                   {"visionBaseUrl": "https://api.deepseek.com.other.invalid", "visionUseChatKey": True}]:
        assert client.post(root, json=change).status_code == 400
    assert client.post(root, json={"apiKey": "rotated-secret"}).status_code == 200
    assert config.get()["visionKey"] == "quote-secret"
    assert config.get()["prompt"] == "只按总宽报价"
    for change in [{"visionKey": "", "visionUseChatKey": True},
                   {"speechUrl": ASR_URL, "speechModel": "deepseek-asr", "speechUseChatKey": True},
                   {"visionKey": "", "prompt": "品名和总宽"}]:
        response = client.post(root, json=change)
        assert response.status_code == 200 and "secret" not in response.text
    assert config.get()["visionKey"] == config.get()["speechKey"] == "rotated-secret"
    assert config.get()["model"] == "deepseek-v4-pro"
    assert "visionUseChatKey" not in config.get() and "speechUseChatKey" not in config.get()


@pytest.mark.parametrize("mode", ["auto", "enabled", "disabled"])
def test_weixin_connection_probe_and_consult_use_same_saved_model(intake, mode):
    import asyncio
    client, user, provider, config = intake
    root = "/api/ai-config"
    patch = dict(weixinMode="custom", weixinModel="deepseek-v4-pro", weixinBaseUrl="https://api.deepseek.com/v1",
                 weixinEndpointPath="/chat/completions", weixinKey="wx-secret", weixinThinking=mode)
    assert client.post(root, json=patch).status_code == 403
    assert client.post(root + "/test/weixin").status_code == 403
    provider.assert_not_called()
    user.update(uid="A")
    saved = client.post(root, json=patch)
    assert saved.status_code == 200 and "secret" not in saved.text
    assert "secret" not in client.get(root).text and saved.json()["config"]["hasWeixinKey"]
    assert client.post(root, json={"weixinKey": ""}).status_code == 200
    assert config.get()["weixinKey"] == "wx-secret" and config.get()["model"] == "text-model"
    provider.return_value = {"choices":[{"message":{"content":json.dumps({"tool":{
        "name":"render", "layout":"front", "appearance":{"ys":"7号色","zmls":"长拉手"}}})}}]}
    result = client.post(root + "/test/weixin")
    assert "通过，保留版式" in result.json()["message"]
    asyncio.run(door_intake.weixin_chat("测试咨询"))
    provider.return_value = {"choices":[{"message":{"content":'{"fields":{}}'}}]}
    asyncio.run(door_intake.extract_fields(door_intake.Intake(text="测试开单"), weixin=True))
    assert provider.await_count == 3
    for call in provider.call_args_list:
        assert call.args == ("https://api.deepseek.com/v1/chat/completions", "wx-secret")
        payload = call.kwargs["json"]
        assert payload["model"] == "deepseek-v4-pro"
        assert payload.get("thinking") == (None if mode == "auto" else {"type":mode})
    assert client.post(root, json={"weixinMode":"inherit"}).status_code == 200
    asyncio.run(door_intake.weixin_chat("跟随对话"))
    assert provider.call_args.args == ("https://example.invalid/v1/chat/completions", "quote-secret")
    assert provider.call_args.kwargs["json"]["model"] == "text-model"
    assert "thinking" not in provider.call_args.kwargs["json"]


def test_weixin_does_not_reuse_secret_on_provider_change(intake):
    client, user, _, config = intake
    user.update(uid="A")
    root = "/api/ai-config"
    assert client.post(root, json={"weixinMode":"custom"}).status_code == 400
    config.update({"baseUrl":"https://api.deepseek.com", "model":"deepseek-v4-pro"})
    patch = {"weixinBaseUrl":"https://api.deepseek.com", "weixinMode":"custom",
             "weixinModel":"test-text", "weixinUseChatKey":True}
    assert client.post(root, json=patch).status_code == 200
    assert config.get()["weixinKey"] == "quote-secret"
    for bad in [{"weixinBaseUrl":"https://other.invalid"}, {"weixinBaseUrl":"http://other.invalid","weixinKey":"x"},
                {"weixinBaseUrl":"https://api.deepseek.com.other.invalid", "weixinUseChatKey":True}]:
        assert client.post(root, json=bad).status_code == 400
    assert config.get()["weixinBaseUrl"] == patch["weixinBaseUrl"]


def test_admin_scenario_uses_only_synthetic_data_and_one_call(intake):
    client, user, provider, _ = intake
    url = "/api/ai-config/test/weixin"
    assert client.post(url, params={"scenario":1}).status_code == 403
    user.update(uid="A")
    assert client.post(url, params={"scenario":10}).status_code == 400
    provider.assert_not_awaited()
    provider.return_value = {"choices":[{"message":{"content":'{"tool":{"name":"edit"}}'}}]}
    assert client.post(url, params={"scenario":1}).json() == {"label":"接着改图","passed":True,"message":""}
    provider.assert_awaited_once()
    assert "虚构测试客户" in str(provider.call_args.kwargs)
    assert client.post(url, params={"scenario":6}).json()["passed"] is False
    provider.side_effect = quote_routes.HTTPException(502, "模型服务返回 429：private-details")
    failed = client.post(url, params={"scenario":3})
    assert failed.status_code == 502 and "429" in failed.text and "private-details" not in failed.text


def test_weixin_pinned_renderer_does_not_silently_switch(intake, monkeypatch):
    import weixin_effect
    client, user, _, config = intake
    user.update(uid="A")
    monkeypatch.setattr(weixin_effect, "ai_config_db", config)
    images = [dict(id="first", hasApiKey=True, updatedAt="2026-01-01"),
              dict(id="later", hasApiKey=True, updatedAt="2026-03-01"),
              dict(id="text", hasApiKey=True, apiType="openai_images_generations")]
    monkeypatch.setattr(weixin_effect.render_db, "list_model_configs", lambda: images)
    assert weixin_effect._model()["id"] == "later"
    def select(id):
        return client.post("/api/ai-config", json={"weixinRenderId":id}).status_code
    assert select("text") == 400 and select("missing") == 400
    assert select("first") == 200 and weixin_effect._model()["id"] == "first"
    images[0]["enabled"] = False
    assert weixin_effect._model() is None
    assert select("") == 200 and weixin_effect._model()["id"] == "later"


def test_visual_evidence_is_not_rewritten_by_chat(intake):
    client, _, provider, config = intake
    config.update({"visionBaseUrl": "https://vision.invalid", "visionKey": "vision-secret", "visionModel": "flash"})
    buf = io.BytesIO()
    Image.new("RGB", (10, 10)).save(buf, "PNG")
    image = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    def answer(width):
        fields = {"dw": {"quote": "宽1800", "value": width, "image": 1},
                  "dh": {"quote": "高2400", "value": 2400, "image": 1}}
        return {"choices": [{"message": {"content": json.dumps({"fields": fields})}}]}
    provider.side_effect = [answer(1800), answer(2000)]
    response = client.post("/api/door-intake/extract", json={"images": [image]}).json()
    assert [f["key"] for f in response["fields"]] == ["dh"]
    assert response["questions"]
    vision, chat = provider.call_args_list
    assert vision.args == ("https://vision.invalid/chat/completions", "vision-secret")
    assert chat.args == ("https://example.invalid/v1/chat/completions", "quote-secret")
    assert "data:image" in str(vision.kwargs) and "data:image" not in str(chat.kwargs)
    assert "宽1800" in str(chat.kwargs)


def test_quote_and_pattern_use_visual_connection(intake, monkeypatch):
    import reference_pattern_routes
    client, _, _, config = intake
    config.update({"visionBaseUrl": "https://vision.invalid", "visionKey": "vision-secret",
                   "visionEndpointPath": "/read", "visionModel": "flash", "prompt": "看含包套总宽"})
    monkeypatch.setattr(reference_pattern_routes, "ai_config_db", config)
    assert reference_pattern_routes.shared_connection()["model"] == "flash"
    def respond(request, **kwargs):
        assert request.full_url == "https://vision.invalid/read"
        assert request.get_header("Authorization") == "Bearer vision-secret"
        payload = json.loads(request.data)
        assert payload["model"] == "flash"
        assert "看含包套总宽" in str(payload["messages"])
        return io.BytesIO(b'{"choices":[{"message":{"content":"{}"}}]}')
    monkeypatch.setattr(quote_routes.urllib.request, "urlopen", respond)
    assert client.post("/api/drawings/analyze", files={"file": ("drawing.png", b"png", "image/png")}).status_code == 200


def test_web_asr_requires_consent_and_sends_only_pcm_file(intake):
    from ai_routing import ASR_URL, wav_bytes
    import wave
    client, _, provider, config = intake
    config.update({"speechUrl": ASR_URL, "speechModel": "deepseek-asr"})
    assert client.get("/api/door-intake/speech-limits").json() == {"maxSeconds": 120}
    url = "/api/door-intake/transcribe"
    sample = {"file": ("a.wav", wav_bytes(bytes(32000)))}
    assert client.post(url, files=sample).status_code == 400
    for bad in (b"invalid", wav_bytes(bytes(121 * 32000))):
        assert client.post(url, files={"file": ("a.wav", bad)}, data={"consent": True}).status_code == 400
    provider.assert_not_called()
    provider.return_value = {"text": "宽1800"}
    assert client.post(url, files=sample, data={"consent": True}).json() == {"text": "宽1800"}
    assert provider.call_args.args == (ASR_URL, "speech-secret")
    assert list(provider.call_args.kwargs) == ["files"]
    with wave.open(io.BytesIO(provider.call_args.kwargs["files"]["file"][1])) as wav:
        assert wav.getparams()[:4] == (1, 2, 16000, 16000)


def test_model_checks_admin_only_and_no_image_generation(intake, monkeypatch):
    from rendering.database import render_db
    import httpx
    client, user, _, config = intake
    root = "/api/ai-config/test/"
    assert client.post(root + "chat").status_code == 403
    user.update(uid="A")
    monkeypatch.setattr(render_db, "get_model_config", lambda *a, **kw: config.get())
    async def request(self, method, url, **kwargs):
        if method == "GET":
            assert url.endswith("/v1/models")
            data = {"data": [{"id": "text-model"}]}
        elif "files" in kwargs:
            data = {"text": ""}
        else:
            assert url.endswith("/chat/completions")
            data = {"choices": [{"message": {"content": "OK"}}]}
        return httpx.Response(200, json=data, request=httpx.Request(method, url))
    monkeypatch.setattr(httpx.AsyncClient, "request", request)
    for kind in ["chat", "vision", "speech", "image?image_id=id"]:
        result = client.post(root + kind)
        assert result.status_code == 200 and "secret" not in result.text



def test_only_grounded_allowed_fields_are_proposed(intake):
    client, _, provider, _ = intake
    result = {"fields": {
        "dw": {"quote": "改成1850", "value": 1850},
        "sel_nk": {"quote": "外开", "value": "外开"},
        "sel_kx": {"quote": "外开", "value": "向北"},
        "dh": {"quote": "高2000", "value": 2000},
        "has_inner": {"quote": "不要内套", "value": False},
        "permissions": {"quote": "外开", "value": "admin"},
    }, "questions": ["高度是否含气窗？"]}
    provider.return_value = {"choices": [{"message": {"content": json.dumps(result)}}]}
    response = client.post("/api/door-intake/extract", json={
        "text": "宽1800，改成1850，外开，不要内套", "conversation": True,
    })
    assert response.status_code == 200
    assert {i["key"]: i["value"] for i in response.json()["fields"]} == {"dw": 1850, "sel_nk": "外开", "has_inner": False}
    assert len(response.json()["questions"]) == 3
    assert provider.call_args.args == ("https://example.invalid/v1/chat/completions", "quote-secret")
    assert "secret" not in response.text
    provider.return_value = {"choices": [{"message": {"content": "not JSON"}}]}
    assert client.post("/api/door-intake/extract", json={"text": "右开"}).status_code == 502


def test_short_answer_uses_context_but_requires_fresh_evidence(intake):
    client, _, provider, _ = intake
    result = {"fields": {"dh": {"value": 2400, "quote": "2400"}, "dw": {"value": 1800, "quote": "宽1800"}},
              "reply": "收到高度。"}
    provider.return_value = {"choices": [{"message": {"content": json.dumps(result)}}]}
    payload = {"context": "宽1800，门框高多少？", "text": "2400"}
    response = client.post("/api/door-intake/extract", json=payload).json()
    assert [f["key"] for f in response["fields"]] == ["dh"]
    assert response["reply"] == result["reply"]
    assert json.loads(provider.call_args.kwargs["json"]["messages"][-1]["content"]) == payload


def test_image_only_and_source_boundaries(intake):
    client, _, provider, _ = intake
    url = "/api/door-intake/extract"
    buf = io.BytesIO()
    Image.new("RGB", (12, 8)).save(buf, "PNG")
    image = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    for images in [[], ["https://example.invalid/picture"], ["data:image/png;base64,YWJj"]]:
        assert client.post(url, json={"images": images, "context": "旧订单"}).status_code == 400
    assert client.post(url, json={"images": [image] * 4}).status_code == 422
    provider.assert_not_called()
    result = {"fields": {
        "dw": {"quote": "宽1800", "value": 1800, "image": 1},
        "dh": {"quote": "高2400", "value": 2400, "image": 2},
        "ys": {"quote": "灰色", "value": "灰色"},
    }}
    provider.return_value = {"choices": [{"message": {"content": json.dumps(result)}}]}
    response = client.post(url, json={"images": [image]}).json()
    assert [(f["key"], f["image"]) for f in response["fields"]] == [("dw", 1)]
    parts = provider.call_args.kwargs["json"]["messages"][-1]["content"]
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_consent_format_and_separate_speech_key(intake):
    client, _, provider, config = intake
    url = "/api/door-intake/transcribe"
    file = {"file": ("private-name.m4a", b"fixture", "audio/mp4")}
    assert client.post(url, files=file).status_code == 400
    assert client.post(url, files={"file": ("bad.txt", b"x")}, data={"consent": "true"}).status_code == 400
    provider.assert_not_called()
    provider.return_value = {"text": "宽1800"}
    assert client.post(url, files=file, data={"consent": "true"}).json() == {"text": "宽1800"}
    assert provider.call_args.args == ("https://speech.invalid/audio/transcriptions", "speech-secret")
    assert provider.call_args.kwargs["files"]["file"][0] == "order.m4a"
    config.update({"speechKey": ""})
    assert client.post(url, files=file, data={"consent": "true"}).status_code == 400
    provider.assert_awaited_once()


def test_config_and_role_boundaries(intake):
    client, user, provider, config = intake
    assert client.get("/api/ai-config").status_code == 403
    for role in ["总工", "初审员"]:
        user["role"] = role
        assert client.post("/api/door-intake/extract", json={"text": "订单"}).status_code == 403
        assert client.post("/api/door-intake/transcribe", files={"file": ("a.wav", b"x")}).status_code == 403
    provider.assert_not_called()
    user.update(uid="A", role="录入员")
    assert "secret" not in client.get("/api/ai-config").text
    saved = client.post("/api/ai-config", json={"speechKey": "", "apiKey": ""})
    assert saved.json()["config"]["hasSpeechKey"] and "secret" not in saved.text
    assert config.get()["speechKey"] == "speech-secret"
    assert client.post("/api/ai-config", json={"speechUrl": "https://other.invalid"}).status_code == 400
    for url in ["http://speech.invalid", "https://[bad", "https://", "https://host:bad/"]:
        assert client.post("/api/ai-config", json={"speechUrl": url, "speechKey": "new"}).status_code == 400
    assert config.get()["speechKey"] == "speech-secret"
    client.app.dependency_overrides.clear()
    assert client.post("/api/door-intake/extract", json={"text": "订单"}).status_code == 401
