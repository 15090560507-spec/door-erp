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
