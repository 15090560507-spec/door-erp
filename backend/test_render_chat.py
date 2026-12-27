import base64
import json

from fastapi.testclient import TestClient

from auth import create_token
from main import app
from rendering import service, storage
from rendering.database import render_db
from rendering.providers.openai_images import _prompt_with_labels

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII=")


def test_chat_reuses_selected_version_and_only_selected_materials(monkeypatch, tmp_path):
    client = TestClient(app, headers={"Authorization": f"Bearer {create_token('B')}"})
    calls = []

    class MockImages:
        def render(self, request):
            calls.append(request)
            return {"images": [{"type": "b64_json", "src": base64.b64encode(PNG).decode()}] * 2}

    monkeypatch.setattr(service, "get_provider", lambda *_: MockImages())
    monkeypatch.setattr(storage, "RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(storage, "TEMP_DIR", str(tmp_path))
    monkeypatch.setattr(storage, "THUMB_DIR", str(tmp_path))
    for name in ("tasks", "assets"):
        monkeypatch.setattr(getattr(render_db, name), "file_path", str(tmp_path / (name + ".json")))
    monkeypatch.setattr(render_db, "get_model_config", lambda *a, **k: {
        "enabled": True, "apiKey": "test-key", "apiType": "openai_images_edits", "id": "test",
    })
    path = tmp_path / "copper.png"
    path.write_bytes(PNG)
    asset = render_db.create_asset({"filePath":str(path), "category":"颜色", "name":"2.5号色"})
    data = {"chat":"true", "modelConfigId":"test", "count":"2", "size":"2k", "prompt":"用2.5号色生成2张不同风格的2k效果图！",
            "referenceBindings":json.dumps({"panel":{"assetIds":[asset["id"]]}})}
    data["referenceOrder"] = json.dumps(["new:hardware:0", "asset:" + asset["id"]])
    res = client.post("/api/render/tasks", data=data, files={
        "lineArt":("line.png",PNG,"image/png"),"hardwareReferences":("handle.png",PNG,"image/png")})
    assert res.status_code == 200, res.text
    first = render_db.get_task(res.json()["task"]["id"])
    assert len(first["images"]) == 2, first.get("errorMessage")
    assert calls[0].count == 2 and calls[0].size == first["size"] == "2k"
    assert "两个独立版本" in calls[0].prompt and "不做拼图" in calls[0].prompt
    handle = first["referenceBindings"]["hardware"]["files"][0]
    assert "图3：颜色" in _prompt_with_labels(calls[0])
    assert calls[0].all_references[0]["id"] == handle["id"]
    data["referenceOrder"] = json.dumps(["stored:" + handle["id"]])
    data.pop("size")
    data.update(parentTaskId=first["id"], parentImageIndex="1", prompt="颜色加深", count="1",
                referenceBindings=json.dumps({"hardware":{"reuseIds":[handle["id"]]}}))
    res = client.post("/api/render/tasks", data=data)
    assert res.status_code == 200, res.text
    second = render_db.get_task(res.json()["task"]["id"])
    assert len(second["images"]) == 1
    assert calls[1].count == 1 and calls[1].size == second["size"] == "1k"
    assert "两个独立版本" not in calls[1].prompt
    assert second["chat"]["threadId"] == first["id"]
    assert second["chat"]["message"] == "颜色加深"
    assert calls[1].line_art == calls[0].line_art
    previous, ref = calls[1].all_references
    assert previous["filePath"] == first["images"][1]["filePath"]
    assert ref["id"] == handle["id"]
    assert "颜色加深" in calls[1].prompt and "2.5号色" not in calls[1].prompt
    data.update(parentImageIndex="10")
    assert client.post("/api/render/tasks", data=data).status_code == 409
    data.update(parentImageIndex="0", referenceBindings=json.dumps({"panel":{"reuseIds":["unknown"]}}))
    assert client.post("/api/render/tasks", data=data).status_code == 409
    assert len(calls) == 2
