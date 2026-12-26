"""Run npm run build:intake in frontend before the integration tests."""
import json
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
import door_intake
import weixin_intake as wx

PATH = "/api/door-intake/weixin"
TOKEN = "test-only-" * 5


@pytest.fixture
def setup(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(wx.router)
    user = {"uid": "A", "role": "录入员"}
    app.dependency_overrides[auth.get_current_user] = lambda: user
    monkeypatch.setattr(wx, "DATABASE", tmp_path / "drafts.db")
    monkeypatch.setenv("WEIXIN_INTAKE_TOKEN", TOKEN)
    monkeypatch.setattr(wx.user_db, "load_all_users", lambda: {"A": {"role": "录入员"}, "B": {"role": "绘图员"}})
    monkeypatch.setattr(door_intake.ai_config_db, "get", lambda: dict(baseUrl="https://example.invalid", apiKey="test", model="mock"))
    model = AsyncMock()
    monkeypatch.setattr(door_intake, "request_model", model)
    client = TestClient(app)

    def send(mid, text, peer="a", token=TOKEN, **kwargs):
        return client.post(PATH + "/message", headers={"Authorization": "Bearer " + token},
                           json={"peer": peer * 64, "mid": mid, "text": text, **kwargs})
    return client, user, model, send


def answer(model, source, **values):
    payload = {"fields": {k: {"value": v, "quote": source} for k, v in values.items()},
               "reply": "猫眼、门铃、付款方式呢？", "questions": ["付款方式呢？"]}
    model.return_value = {"choices": [{"message": {"content": json.dumps(payload)}}]}


def test_form_questions_corrections_and_new_order(setup):
    client, _, model, send = setup
    code = client.post(PATH + "/code").json()["command"]
    assert "已绑定" in send("0", code).json()["reply"]
    text = "杭州张老板，对开门，宽1800高2400，右外开，外包套160"
    answer(model, text, dhdw="杭州张老板", door_type="对开门", dw=1800, dh=2400, sel_kx="右开",
           sel_nk="外开", has_outer=True, trim_front_in=160)
    first = send("1", text).json()["reply"]
    missing = first.split("请补充", 1)[1]
    for label in ("颜色", "门扇厚度", "正面款式", "反面款式", "外包套款式", "正面拉手", "反面拉手",
                  "锁体类型", "开启机构", "指纹锁", "数量", "产品名称"):
        assert missing.count(label) == 1
    assert not any(label in missing for label in ("门框总宽", "门框总高", "开向", "外包套宽", "内包套", "门型", "订货单位"))
    assert "付款" not in first and "子母" not in first
    assert send("check", "查看草稿").json()["reply"] == first
    assert send("1", text).json()["reply"] == first
    model.assert_awaited_once()
    text = "2号色，门扇厚90，正反面平板，工字形包套"
    answer(model, text, ys="2号色", mshd=90, zmks="平板", fmks="平板", trim_style_outer="工字形包套")
    second = send("2", text).json()["reply"].split("请补充", 1)[1]
    assert not any(label in second for label in ("颜色", "款式", "门扇厚度"))
    assert all(label in second for label in ("正面拉手", "反面拉手", "锁体类型", "开启机构", "指纹锁"))
    context = json.loads(model.call_args.kwargs["json"]["messages"][1]["content"])["context"]
    assert json.loads(context)["question"] == "请补充" + missing
    text = "不锈钢镀铜门1樘，改3号色，正反面标配拉手，霸王锁体，三维可调合页，无指纹锁"
    answer(model, text, sl="1", product_name="不锈钢镀铜门", ys="3号色", zmls="标配拉手", fmls="标配拉手", st_val="霸王锁体",
           sel_hys="三维可调合页", fingerprint_lock="无")
    summary = send("3", text).json()["reply"]
    assert "3号色" in summary and "2号色" not in summary and "尚未正式提交" in summary
    assert send("4", "查看草稿").json()["reply"] == summary
    answer(model, "王老板", dhdw="王老板")
    assert "未合并" in send("5", "王老板").json()["reply"]
    send("6", "新单")
    send("7", "王老板")
    items = client.get(PATH + "/drafts").json()["items"]
    assert len(items) == 2
    new = client.get(PATH + "/drafts/" + items[0]["id"]).json()
    assert [f["value"] for f in new["fields"]] == ["王老板"]
    assert "1800" not in new["text"]


def test_access_expiry_and_revocation(setup, monkeypatch):
    client, user, model, send = setup
    code = client.post(PATH + "/code").json()["command"]
    assert send("1", code, token="wrong").status_code == 401
    with wx.db() as con:
        con.execute("UPDATE codes SET expires=0")
    assert "过期" in send("2", code).json()["reply"]
    code = client.post(PATH + "/code").json()["command"]
    send("3", code)
    assert "无效" in send("4", code, peer="b").json()["reply"]
    assert "先在 ERP" in send("5", "客户", peer="b").json()["reply"]
    model.assert_not_called()
    answer(model, "张三", dhdw="张三")
    send("6", "张三")
    path = PATH + "/drafts/" + client.get(PATH + "/drafts").json()["items"][0]["id"]
    user["uid"] = "B"
    assert client.get(path).status_code == client.delete(path).status_code == 404
    assert not client.get(PATH + "/drafts").json()["items"]
    user["role"] = "初审员"
    assert client.post(PATH + "/code").status_code == 403
    user.update(uid="A", role="录入员")
    client.delete(PATH + "/binding")
    assert "先在 ERP" in send("7", "查看草稿").json()["reply"]
    assert client.delete(path).status_code == 200
    assert client.get(path).status_code == 404
    monkeypatch.delenv("WEIXIN_INTAKE_TOKEN")
    assert send("8", "客户").status_code == 404
    model.assert_awaited_once()


def test_probe_and_clarification(setup):
    client, _, model, send = setup
    assert "表单规则可用" in send("1", "接单状态").json()["reply"]
    model.assert_not_called()
    send("2", client.post(PATH + "/code").json()["command"])
    model.return_value = {"choices": [{"message": {"content": '{"fields":{},"questions":["size","transom","size"]}'}}]}
    reply = send("3", "门洞宽1800，带气窗").json()["reply"]
    assert reply.count("请确认是门框总尺寸还是见光尺寸？") == 1
    assert "门框高度是否包含气窗" in reply and "颜色" in reply and "锁体类型" in reply


def test_conditional_checklist():
    def ask(**patch):
        return wx.review([{"key": k, "value": v} for k, v in patch.items()], [])

    plaque = ask(product_name="牌匾", dw=900, sl="1 樘")
    assert "高度" in plaque and "颜色" in plaque and "订货单位" in plaque
    assert not any(k in plaque for k in ("宽度", "门型", "包套", "拉手", "指纹锁", "数量", "产品名称"))
    door = ask(light_w=900, has_outer=False, has_inner=True, sel_qc="玻璃", sel_kx="右开")
    assert all(k in door for k in ("见光高", "内包套宽", "内包套款式", "气窗高", "内外开向"))
    assert not any(k in door for k in ("门框总宽", "门框总高", "外包套", "左右开向", "见光宽", "压框建议"))
    invalid = ask(dw=12, dh=18, has_outer=False, has_inner=False)
    assert "宽度异常" in invalid and "高度异常" in invalid and "颜色" in invalid
    assert "包套" not in invalid


def test_unbind_during_inference(setup):
    client, _, model, send = setup
    send("1", client.post(PATH + "/code").json()["command"])
    answer(model, "张三", dhdw="张三")

    async def delayed(*args, **kwargs):
        wx.unbind({"uid": "A"})
        return model.return_value

    model.side_effect = delayed
    assert send("2", "张三").status_code == 409
    assert not client.get(PATH + "/drafts").json()["items"]
