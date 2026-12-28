import base64
import json
from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image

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

    # Temporary photos and swatches share the panel upload bucket, not the
    # same purpose. Their actual numbering changes when editing a result.
    data = {"chat":"true", "modelConfigId":"test", "prompt":"按所选素材生成门类效果图",
            "referenceBindings":json.dumps({"panel":{"assetIds":[asset["id"]]}}),
            "referenceOrder":json.dumps(["new:panel:0", "new:panel:1", "asset:"+asset["id"]]),
            "referenceUses":json.dumps(["component", "door-texture", "door-color"])}
    res = client.post("/api/render/tasks", data=data, files=[
        ("lineArt", ("line.png", PNG, "image/png")),
        ("panelReferences", ("door.png", PNG, "image/png")),
        ("panelReferences", ("sample.png", PNG, "image/png")),
    ])
    assert res.status_code == 200, res.text
    mixed = render_db.get_task(res.json()["task"]["id"])
    style, texture = mixed["referenceBindings"]["panel"]["files"]
    assert texture["category"] == "纹理"
    assert mixed["chat"]["referenceUses"] == {
        style["id"]: "component", texture["id"]: "door-texture", asset["id"]: "door-color"}
    prompt = calls[-1].prompt
    assert "图2：门扇款式「door.png」" in prompt and "分格、尺寸和比例服从图1" in prompt
    assert "图3：纹理「sample.png」" in prompt and "不取样板颜色" in prompt
    assert "图4：颜色「2.5号色」" in prompt and "不采用其纹理" in prompt
    assert prompt.count("整门金属面（门扇、门框和门套，不含五金和玻璃）") == 2
    data.update(parentTaskId=mixed["id"], parentImageIndex="0", prompt="再亮一点",
                referenceBindings=json.dumps({"panel":{"reuseIds":[style["id"]],"assetIds":[asset["id"]]},
                                              "frame":{"reuseIds":[texture["id"]]}}),
                referenceOrder=json.dumps(["stored:"+style["id"],"stored:"+texture["id"],"asset:"+asset["id"]]),
                referenceUses=json.dumps(["component","texture","door-color"]))
    res = client.post("/api/render/tasks", data=data)
    assert res.status_code == 200, res.text
    assert "图3：门扇款式" in calls[-1].prompt
    assert "图4：纹理「sample.png」，仅将表面纹路、走向和质感应用于门框" in calls[-1].prompt
    assert "图5：颜色" in calls[-1].prompt
    data["referenceUses"] = '["unknown"]'
    assert client.post("/api/render/tasks", data=data).status_code == 400
    assert len(calls) == 4


def test_decor_positions_preserve_clean_line_and_follow_reordered_references(monkeypatch, tmp_path):
    client = TestClient(app, headers={"Authorization": f"Bearer {create_token('B')}"})
    for name in ("RESULTS_DIR", "TEMP_DIR", "THUMB_DIR"):
        monkeypatch.setattr(storage, name, str(tmp_path))
    monkeypatch.setattr(render_db.tasks, "file_path", str(tmp_path / "tasks.json"))
    monkeypatch.setattr(render_db, "get_model_config", lambda *a, **k: {
        "enabled": True, "apiKey": "test", "apiType": "openai_images_edits", "id": "test"})
    calls = []

    class MockImages:
        def render(self, request):
            calls.append(request)
            return {"images": [{"type": "b64_json", "src": base64.b64encode(PNG).decode()}]}

    monkeypatch.setattr(service, "get_provider", lambda *_: MockImages())
    buf = BytesIO()
    Image.new("RGB", (400, 600), "white").save(buf, "PNG")
    files = [("lineArt", ("door.png",buf.getvalue(),"image/png")),
             ("panelReferences", ("dragon.png", PNG, "image/png")),
             ("trimReferences", ("leaf.png", PNG, "image/png"))]
    region = [100,200,500,600]
    data = {"chat":"true", "modelConfigId":"test", "prompt":"圆内按参考图补盘龙",
            "referenceOrder":json.dumps(["new:trim:0", "new:panel:0"]),
            "referenceUses":json.dumps(["ornament","disc"])}
    for invalid in ({"new:panel:0":[100,200,90,600]}, {"unknown":region}, {"new:panel:0":[0,0,1001,800]}):
        res = client.post("/api/render/tasks", data=dict(data, referenceRegions=json.dumps(invalid)), files=files)
        assert res.status_code == 400
    assert not calls
    data["referenceRegions"] = json.dumps({"new:panel:0":region})
    res = client.post("/api/render/tasks", data=data, files=files)
    assert res.status_code == 200, res.text
    assert len(calls) == 1
    req = calls[0]
    leaf, disc, guide = req.all_references
    assert leaf["category"] == "花件" and disc["category"] == "圆盘造型"
    assert guide["role"] == "placement" and "图4：图1的定位副本" in req.prompt
    assert "图3：圆盘造型" in req.prompt and "定位图编号3" in req.prompt and "两半圆" in req.prompt
    with Image.open(req.line_art["filePath"]) as clean, Image.open(guide["filePath"]) as marked:
        assert marked.size == clean.size == (400,600)
        assert clean.getpixel((40,120)) == (255,255,255)
        assert marked.getpixel((40,120)) == (227,39,85)
    root = res.json()["task"]
    assert root["chat"]["referenceRegions"] == {disc["id"]:region}
    data.update(parentTaskId=root["id"], parentImageIndex="0", prompt="加深颜色",
                referenceOrder=json.dumps(["stored:"+disc["id"]]),
                referenceRegions=json.dumps({"stored:"+disc["id"]:region}),
                referenceUses=json.dumps(["disc"]), referenceBindings=json.dumps({"panel":{"reuseIds":[disc["id"]]}}))
    assert client.post("/api/render/tasks", data=data).status_code == 200
    assert "图3：圆盘造型" in calls[1].prompt and "定位图编号3" in calls[1].prompt
    assert calls[1].all_references[0]["role"] == "previous"


def test_conversations_are_scoped_and_keep_shared_drawings(monkeypatch, tmp_path):
    for name in ("tasks", "answers", "conversations"):
        monkeypatch.setattr(getattr(render_db, name), "file_path", str(tmp_path / (name + ".json")))
    client = TestClient(app, headers={"Authorization": f"Bearer {create_token('B')}"})
    root = render_db.create_task({"prompt": "门框"})
    key = root["id"]
    render_db.create_task({"chat": {"threadId": key, "message": "加深"}})
    render_db.save_answer("B", {"id": "q1", "threadId": key, "createdAt": "2030", "question": "提问"})
    base = "/api/render/conversations"
    url = base + "/" + key
    assert client.get(base).json()["history"][0]["count"] == 3
    assert client.patch(url, json={"name": " "}).status_code == 400
    assert client.patch(url, json={"name": "样板房", "pinned": True}).status_code == 200
    item = client.get(base).json()["history"][0]
    assert item["name"] == "样板房" and item["pinned"]
    assert len(client.get(url).json()["tasks"]) == 2
    assert client.delete(url).status_code == 200
    assert client.get(url).status_code == 404
    assert client.get(base).json()["history"] == []
    other = render_db.conversation_history("A")[0]
    assert other["count"] == 2 and "name" not in other and "pinned" not in other
    assert render_db.get_task(key)


def test_batch_history_writes_once_and_preserves_other_accounts(monkeypatch, tmp_path):
    for name in ("tasks", "answers", "conversations"):
        monkeypatch.setattr(getattr(render_db, name), "file_path", str(tmp_path / (name + ".json")))
    client = TestClient(app, headers={"Authorization": f"Bearer {create_token('B')}"})
    shared = render_db.create_task({"prompt": "铜门"})["id"]
    render_db.create_task({"chat": {"threadId": shared, "message": "换颜色"}})
    for uid in ("A", "B"):
        render_db.save_answer(uid, {"id": uid, "threadId": "private"+uid, "createdAt": "2030", "question": "看图"})
    url = "/api/render/conversations/batch"
    ids = [shared, "privateB", shared]
    assert client.post(url, json={"ids": [], "action": "delete"}).status_code == 422
    assert client.post(url, json={"ids": ids, "action": "rename"}).status_code == 422
    assert client.post(url, json={"ids": [shared, "privateA"], "action": "delete"}).status_code == 404
    assert len(render_db.conversation_history("B")) == 2
    from unittest.mock import patch
    with patch.object(render_db.tasks, "load", wraps=render_db.tasks.load) as read, \
            patch.object(render_db.conversations, "update", wraps=render_db.conversations.update) as write:
        assert client.post(url, json={"ids": ids, "action": "pin"}).status_code == 200
        read.assert_called_once()
        write.assert_called_once()
    assert all(row["pinned"] for row in render_db.conversation_history("B"))
    assert client.post(url, json={"ids": ids, "action": "unpin"}).status_code == 200
    assert not any(row["pinned"] for row in render_db.conversation_history("B"))
    for _ in range(2):
        assert client.post(url, json={"ids": ids, "action": "delete"}).status_code == 200
    assert not render_db.conversation_history("B")
    assert len(render_db.conversation_history("A", shared)["tasks"]) == 2
    assert len(render_db.conversation_history("A")) == 2
    assert client.post(url, json={"ids": ids, "action": "pin"}).status_code == 404


def test_edit_mask_only_changes_selected_pixels(monkeypatch, tmp_path):
    client = TestClient(app, headers={"Authorization": f"Bearer {create_token('B')}"})
    for name in ("RESULTS_DIR", "TEMP_DIR", "THUMB_DIR"):
        monkeypatch.setattr(storage, name, str(tmp_path))
    monkeypatch.setattr(render_db.tasks, "file_path", str(tmp_path / "tasks.json"))
    monkeypatch.setattr(render_db, "get_model_config", lambda *a, **k: {
        "enabled": True, "apiKey": "test", "apiType": "openai_images_edits", "id": "test"})
    calls = []

    def png(image):
        buf = BytesIO()
        image.save(buf, "PNG")
        return buf.getvalue()

    class MockImages:
        def render(self, req):
            calls.append(req)
            data = png(Image.new("RGB", (12, 8), "red"))
            return {"images": [{"type": "b64_json", "src": base64.b64encode(data).decode()}]}

    monkeypatch.setattr(service, "get_provider", lambda *_: MockImages())
    source = Image.new("RGB", (6, 4), "navy")
    path = tmp_path / "base.png"
    source.save(path)
    root = render_db.create_task({"files": [{"role": "line_art", "filePath": str(path)}]})
    render_db.update_task(root["id"], {"images": [{"filePath": str(path), "src": "/base.png"}]})
    data = {"chat":"true", "modelConfigId":"test", "prompt":"改为红色",
            "parentTaskId":root["id"], "parentImageIndex":"0"}

    def submit(mask):
        return client.post("/api/render/tasks", data=data, files={"editMask": ("sel.png", png(mask), "image/png")})

    mask = Image.new("L", source.size)
    assert submit(mask).status_code == 400
    assert submit(Image.new("L", (2, 2), 255)).status_code == 400
    mask.paste(255, (1, 1, 4, 3))
    response = submit(mask)
    assert response.status_code == 200, response.text
    task = render_db.get_task(response.json()["task"]["id"])
    assert len(calls) == 1 and calls[0].all_references[-1]["role"] == "edit_mask"
    assert "图3：图2的精确选区" in calls[0].prompt
    with Image.open(task["images"][0]["filePath"]) as result:
        source.paste("red", (1, 1, 4, 3))
        assert result.size == source.size and result.convert("RGB").tobytes() == source.tobytes()
    assert Image.open(path).getpixel((1, 1)) == (0, 0, 128)
