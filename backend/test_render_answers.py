import base64
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from auth import create_token
from main import app
from rendering import answers, service, storage
from rendering.database import render_db

URL = "/api/render/answers"


def client(uid):
    return TestClient(app, headers={"Authorization": f"Bearer {create_token(uid)}"})


def png(color):
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    for table in ("answers", "tasks", "assets"):
        monkeypatch.setattr(getattr(render_db, table), "file_path", str(tmp_path / (table + ".json")))
    for directory in ("TEMP_DIR", "RESULTS_DIR", "THUMB_DIR"):
        monkeypatch.setattr(storage, directory, str(tmp_path))
    monkeypatch.setattr(answers.ai_config_db, "get", lambda: {
        "baseUrl": "https://chat.test/v1", "model": "chat", "apiKey": "private-chat",
        "visionBaseUrl": "https://vision.test", "visionModel": "vision", "visionKey": "private-vision",
    })
    calls, renders = [], []

    async def reply(url, key, json):
        calls.append((url, key, json))
        return {"choices": [{"message": {"content": "902" if json["model"] == "chat" else "蓝色"}}]}

    class MockImages:
        def render(self, request):
            renders.append(request)
            return {"images": [{"type": "b64_json", "src": base64.b64encode(png(c)).decode()}
                               for c in ("red", "blue")]}

    monkeypatch.setattr(answers, "request_model", reply)
    monkeypatch.setattr(service, "get_provider", lambda *_: MockImages())
    monkeypatch.setattr(render_db, "get_model_config", lambda *a, **k: {
        "enabled": True, "apiKey": "private-image", "apiType": "openai_images_edits", "id": "test",
    })
    return client("B"), calls, renders


def test_questions_without_image_config_and_private_followup(workspace, monkeypatch):
    c, calls, renders = workspace
    monkeypatch.setattr(render_db, "get_model_config", lambda *a, **k: pytest.fail("unexpected image model"))
    payload = {"mode": "text", "question": "250+652等于多少呢"}
    assert TestClient(app).post(URL, data=payload).status_code == 401
    first = c.post(URL, data=payload).json()["turn"]
    assert first["answer"] == "902" and first["imageCount"] == 0
    assert calls[0][:2] == ("https://chat.test/v1/chat/completions", "private-chat")
    assert calls[0][2]["messages"][-1]["content"] == payload["question"]
    assert "tools" not in calls[0][2]
    followup = {**payload, "question": "再加一呢", "threadId": first["threadId"]}
    assert client("A").get(URL).json() == {"answers": []}
    assert client("A").post(URL, data=followup).status_code == 404
    assert c.post(URL, data=followup).status_code == 200
    assert calls[1][2]["messages"][-2] == {"role": "assistant", "content": "902"}
    assert len(c.get(URL).json()["answers"]) == 2
    assert "private-" not in c.get(URL).text
    assert not renders and not render_db.list_tasks()


def test_text_then_render_then_ask_and_edit_version_two(workspace):
    c, calls, renders = workspace
    first = c.post(URL, data={"mode": "text", "question": "给我一个设计建议"}).json()["turn"]
    thread = first["threadId"]
    data = {"threadId": thread, "chat": "true", "modelConfigId": "test", "prompt": "生成两张铜门图", "count": 2}
    files = {"lineArt": ("door.png", png("white"), "image/png")}
    assert client("A").post("/api/render/tasks", data=data, files=files).status_code == 400
    task_id = c.post("/api/render/tasks", data=data, files=files).json()["task"]["id"]
    task = render_db.get_task(task_id)
    assert task["chat"]["threadId"] == thread
    assert "设计建议" not in renders[0].prompt
    selection = {"taskId": task_id, "threadId": thread, "imageIndex": 1}
    question = {**selection, "mode": "text", "question": "250+652等于多少呢"}
    assert c.post(URL, data=question).json()["turn"]["answer"] == "902"
    assert isinstance(calls[-1][2]["messages"][-1]["content"], str)
    assert "data:image" not in str(calls[-1])
    visual = {**selection, "mode": "vision", "question": "所选效果图是什么颜色？", "pictures": ["line", "result"]}
    assert c.post(URL, data=visual).json()["turn"]["answer"] == "蓝色"
    assert calls[-1][:2] == ("https://vision.test/chat/completions", "private-vision")
    parts = calls[-1][2]["messages"][-1]["content"]
    assert parts[3] == answers._picture(png("blue"))
    assert len(renders) == 1 and len(render_db.list_tasks()) == 1
    edit = {"chat": "true", "modelConfigId": "test", "prompt": "颜色加深",
            "parentTaskId": task_id, "parentImageIndex": 1}
    changed = c.post("/api/render/tasks", data=edit).json()["task"]
    assert changed["chat"]["threadId"] == thread
    assert renders[-1].style_reference["filePath"] == task["images"][1]["filePath"]
    assert len(renders) == 2


def test_visual_upload_validation_and_no_fallback(workspace, monkeypatch):
    c, calls, renders = workspace
    question = {"mode": "vision", "question": "这是什么颜色？"}
    assert c.post(URL, data=question).status_code == 400
    assert c.post(URL, data={**question, "pictures": "result", "imageIndex": 0}).status_code == 409
    assert c.post(URL, data={**question, "pictures": "file:///tmp/random"}).status_code == 409
    files = {"uploads": ("test.png", png("blue"), "image/png")}
    assert c.post(URL, data={**question, "mode": "text"}, files=files).status_code == 400
    assert not calls
    response = c.post(URL, data={**question, "pictures": "upload"}, files=files)
    assert response.json()["turn"]["imageCount"] == 1
    assert "base64" not in c.get(URL).text
    monkeypatch.setattr(answers.ai_config_db, "get", lambda: {})
    assert c.post(URL, data={**question, "mode": "text"}).status_code == 400
    assert len(calls) == 1 and not renders


def test_invalid_model_reply_cannot_create_a_render_or_leak_credentials(workspace, monkeypatch):
    c, calls, renders = workspace

    async def bad_response(*a, **k):
        return {"error": "private-key", "images": ["bad"]}

    monkeypatch.setattr(answers, "request_model", bad_response)
    response = c.post(URL, data={"mode": "text", "question": "你好"})
    assert response.status_code == 502 and "private-key" not in response.text
    assert not renders and not c.get(URL).json()["answers"]
