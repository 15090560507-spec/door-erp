"""Exercise AI review endpoints without sending any data outside the test process."""
import json
from unittest.mock import AsyncMock

import pytest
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
