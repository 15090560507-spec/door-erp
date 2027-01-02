"""Run npm run build:intake in frontend before the integration tests."""
import base64
import io
import json
import re
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import auth
import door_intake
import weixin_intake as wx
import weixin_effect as effect
import weixin_quote as pricing
from rendering import database, service, storage

PATH = "/api/door-intake/weixin"
TOKEN = "test-only-" * 5


@pytest.fixture
def setup(tmp_path, monkeypatch):
    import main
    from database import ImageStore, TaskDatabaseManager
    tasks = TaskDatabaseManager(str(tmp_path / "drawings.json"), str(tmp_path / "history"),
                                ImageStore(str(tmp_path / "photos")))
    monkeypatch.setattr(main, "task_db", tasks)
    app = FastAPI()
    app.include_router(wx.router)
    app.state.drawing_executor = main.app.state.drawing_executor
    app.state.sync_weixin_task = main._sync_weixin_task
    app.state.confirm_weixin_revision = main._confirm_weixin_revision
    app.state.validate_weixin_revision = main._validate_task_params
    app.state.render_weixin_sheet = Mock(return_value=b"jpg")
    user = {"uid": "A", "name": "测试销售", "role": "录入员"}
    app.dependency_overrides[auth.get_current_user] = lambda: user
    monkeypatch.setattr(wx, "DATABASE", tmp_path / "drafts.db")
    monkeypatch.setattr(wx.weixin_tasks, "TASKS_DB_FILE", tasks.file_path)
    monkeypatch.setenv("WEIXIN_INTAKE_TOKEN", TOKEN)
    # Existing command-dispatch cases are the fallback contract. The dialogue cases below
    # use the production default, including the configured model and real ERP tool handlers.
    monkeypatch.setenv("WEIXIN_AGENT_MODE", "legacy")
    monkeypatch.setattr(wx.user_db, "load_all_users", lambda: {"A": {"role": "录入员", "name": "测试销售"}, "B": {"role": "绘图员"}})
    monkeypatch.setattr(door_intake.ai_config_db, "get", lambda: dict(baseUrl="https://example.invalid", apiKey="test", model="mock"))
    model = AsyncMock()
    monkeypatch.setattr(door_intake, "request_model", model)
    client = TestClient(app)

    def send(mid, text, peer="a", token=TOKEN, accept="application/json, image/jpeg", **kwargs):
        return client.post(PATH + "/message", headers={"Authorization": "Bearer " + token, "Accept": accept},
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
    checklist = first.split("请补充", 1)[1]
    missing, optional = checklist.split("选填项（只问一次")
    for label in ("材料厚度", "墙厚", "拉手尺寸", "合页数量", "锁芯离地高度", "框套一体或分体", "安装方式",
                  "气窗", "内包套", "交货日期", "项目名称", "订单号", "玻璃规格", "立柱"):
        assert optional.count(label) == 1
    assert "1050mm" in optional and "外包套" not in optional and "中门宽" not in optional
    for label in ("颜色", "门扇厚度", "正面款式", "反面款式", "外包套款式", "正面拉手", "反面拉手",
                  "锁体类型", "开启机构", "指纹锁", "数量", "产品名称"):
        assert missing.count(label) == 1
    assert not any(label in missing for label in ("门框总宽", "门框总高", "开向", "外包套宽", "内包套", "门型", "订货单位"))
    assert "付款" not in first and "子母" not in first
    current = send("check", "查看草稿").json()["reply"]
    assert "交货日期" not in current and "正面拉手" in current
    assert send("1", text).json()["reply"] == first
    model.assert_awaited_once()
    text = "2号色，门扇厚90，正反面平板，工字形包套"
    answer(model, text, ys="2号色", mshd=90, zmks="平板", fmks="平板", trim_style_outer="工字形包套")
    second = send("2", text).json()["reply"].split("请补充", 1)[1]
    assert not any(label in second for label in ("颜色", "款式", "门扇厚度", "选填项", "墙厚", "安装方式"))
    assert all(label in second for label in ("正面拉手", "反面拉手", "锁体类型", "开启机构", "指纹锁"))
    context = json.loads(model.call_args.kwargs["json"]["messages"][1]["content"])["context"]
    assert json.loads(context)["question"] == "请补充" + checklist
    text = "不锈钢镀铜门1樘，改3号色，正反面标配拉手，霸王锁体，三维可调合页，无指纹锁"
    answer(model, text, sl="1", product_name="不锈钢镀铜门", ys="3号色", zmls="标配拉手", fmls="标配拉手", st_val="霸王锁体",
           sel_hys="三维可调合页", fingerprint_lock="无")
    summary = send("3", text).json()["reply"]
    assert "3号色" in summary and "2号色" not in summary and "已同步到待绘制" in summary
    assert "必填项已齐" in summary and "选填项" not in summary
    assert send("4", "查看草稿").json()["reply"] == summary
    assert model.await_count == 3
    answer(model, "王老板", dhdw="王老板")
    assert "未合并" in send("5", "王老板").json()["reply"]
    send("6", "新单")
    send("7", "王老板")
    items = client.get(PATH + "/drafts").json()["items"]
    assert len(items) == 2
    new = client.get(PATH + "/drafts/" + items[0]["id"]).json()
    assert [f["value"] for f in new["fields"]] == ["王老板"]
    assert "1800" not in new["text"]


@pytest.mark.parametrize("prefix", ["新单：", "画图，"])
def test_new_customer_in_one_turn_preserves_original_order(setup, monkeypatch, prefix):
    client, _, model, send = setup
    monkeypatch.setattr(door_intake.ai_config_db, "get", lambda: dict(
        baseUrl="https://api.deepseek.com", apiKey="test", model="deepseek-v4-pro"))
    send("bind", client.post(PATH + "/code").json()["command"])
    answer(model, "杭州张老板，宽1800，2号色", dhdw="杭州张老板", dw=1800, ys="2号色")
    send("first", "杭州张老板，宽1800，2号色")
    old = client.get(PATH + "/drafts").json()["items"][0]["id"]
    text = "哈尔滨张总，门宽度1970*高2930，无门套，长拉手，嵌入式指纹锁，正面6毫米，反面4毫米，可拆卸合页"
    answer(model, text, dhdw="哈尔滨张总", dw=1970, dh=2930, has_outer=False, has_inner=False, sel_hys="可拆卸合页")
    if prefix == "画图，":
        msg = model.return_value["choices"][0]["message"]
        msg["content"] = json.dumps({**json.loads(msg["content"]), "orderIntent": "new"})
    reply = send("second", prefix + text).json()["reply"]
    assert "上一单已保留" in reply and "1970 × 2930" in reply and "选填项" in reply
    assert "2号色" not in reply and "未合并" not in reply
    payload = model.call_args.kwargs["json"]
    assert payload["model"] == "deepseek-v4-pro" and "thinking" not in payload
    assert "orderIntent" in payload["messages"][0]["content"]
    context = json.loads(json.loads(payload["messages"][1]["content"])["context"])
    assert bool(context["known"]) == (prefix == "画图，")
    assert send("second", prefix + text).json()["reply"] == reply
    latest, prior = client.get(PATH + "/drafts").json()["items"]
    assert prior["id"] == old and "杭州张老板" in prior["title"]
    draft = client.get(PATH + "/drafts/" + latest["id"]).json()
    assert draft["turn"] == 1 and text in draft["text"] and "杭州" not in draft["text"]
    assert "ys" not in {field["key"] for field in draft["fields"]}
    assert model.await_count == 2


def test_uncertain_or_unreadable_new_message_keeps_current_order(setup):
    client, _, model, send = setup
    send("bind", client.post(PATH + "/code").json()["command"])
    answer(model, "杭州张老板", dhdw="杭州张老板")
    send("first", "杭州张老板")
    answer(model, "王老板", dhdw="王老板")
    msg = model.return_value["choices"][0]["message"]
    msg["content"] = json.dumps({**json.loads(msg["content"]), "orderIntent": "clarify"})
    assert "未合并" in send("other", "王老板").json()["reply"]
    answer(model, "另外做一扇宽1600", dw=1600)
    msg = model.return_value["choices"][0]["message"]
    msg["content"] = json.dumps({**json.loads(msg["content"]), "orderIntent": "new"})
    assert "未合并" in send("ambiguous", "另外做一扇宽1600").json()["reply"]
    answer(model, "看不清")
    assert "没有改动" in send("bad", "新单：看不清").json()["reply"]
    view = send("view", "查看草稿").json()["reply"]
    assert "杭州张老板" in view and "1600" not in view
    assert len(client.get(PATH + "/drafts").json()["items"]) == 1


def test_erp_menu_and_private_links(setup):
    client, user, model, send = setup
    home = wx.ERP_HOME
    assert home + "?wx=drafts" in send("hello", "你好").json()["reply"]
    code = client.post(PATH + "/code").json()["command"]
    assert home in send("bind", code).json()["reply"]
    answer(model, "张老板", dhdw="张老板")
    first = send("first", "张老板").json()["reply"]
    assert home in first and "请补充" in first
    assert send("first", "张老板").json()["reply"] == first
    assert home not in send("second", "张老板").json()["reply"]
    item = client.get(PATH + "/drafts").json()["items"][0]
    link = home + "?wx=" + item["id"]
    for msg in ("菜单", "你好！", "erp"):
        menu = send(msg, msg).json()["reply"]
        for destination in ("entry", "drafts", "render", "quote", item["id"]):
            assert home + "?wx=" + destination in menu
        assert "张老板" not in menu and code not in menu
    assert link in send("view", "查看草稿").json()["reply"]
    assert link not in send("different", "菜单", peer="b").json()["reply"]
    assert model.await_count == 2
    user["uid"] = "B"
    assert client.get(PATH + "/drafts/" + item["id"]).status_code == 404
    with wx.db() as con:
        con.execute("UPDATE receipts SET created=created-21601")
    assert home in send("next", "新单").json()["reply"]
    assert link not in send("after", "菜单").json()["reply"]


def approval(reply):
    command = re.search(r"确认修改原单 \d{6}", reply)
    assert command, reply
    return command[0]


def confirm_change(send, mid, text):
    reply = send(mid, text).json()["reply"]
    assert "修改记录已保存" in send("confirm-" + mid, approval(reply)).json()["reply"]
    return reply


def test_print_bound_draft_links_one_pending_drawing(setup):
    import main
    client, _, model, send = setup
    plot = client.app.state.render_weixin_sheet = Mock(return_value=b"jpg bytes")
    send("0", client.post(PATH + "/code").json()["command"])
    assert "暂无" in send("1", "生成线稿").json()["reply"]
    answer(model, "测试客户", dhdw="测试客户")
    send("2", "测试客户")
    assert "颜色" in send("3", "生成线稿").json()["reply"]
    text = "对开门，宽1800高2400，右外开，外包套160"
    answer(model, text, product_name="不锈钢镀铜门", sl="1", door_type="对开门", dw=1800, dh=2400,
           sel_kx="右开", sel_nk="外开", has_outer=True, trim_front_in=160, trim_style_outer="工字形",
           mshd=90, ys="2号色", zmks="平板", fmks="平板", zmls="标配", fmls="标配", st_val="霸王锁体",
           sel_hys="三维可调合页", fingerprint_lock="无")
    send("4", text)
    assert "先在 ERP" in send("other", "生成线稿", peer="b").json()["reply"]
    assert "更新" in send("old", "生成线稿", accept="*/*").json()["reply"]
    plot.assert_not_called()
    before = send("5", "查看草稿").json()
    initial, = main.task_db.load_all_tasks()
    assert initial["id"] in before["reply"] and "已同步到待绘制" in before["reply"]
    response = send("6", "生成线稿")
    assert response.headers["content-type"] == "image/jpeg" and response.content == b"jpg bytes"
    assert response.headers["cache-control"] == "no-store"
    form = plot.call_args.args[0]
    assert form["trim_style_outer"] == "工字形包套"
    assert form["zmls"] == form["fmls"] == "标配拉手"
    assert (form["dw"], form["dh"], form["fw_left_str"], form["trim_front_in"]) == (1800, 2400, "55/62", 160)
    after = send("7", "查看草稿").json()
    task, = main.task_db.load_all_tasks()
    assert task["id"] in after["reply"] and "未送审" in after["reply"] and "尚未正式提交" not in after["reply"]
    assert task["status"] == "待绘制" and task["from_weixin"] and not task["ref_text"]
    assert task["customer"] == "测试客户" and task["size"] == "1800 x 2400 (门框)"
    assert response.headers["x-door-task"] == task["id"] and response.headers["x-door-sync"] == "ok"
    item, = client.get(PATH + "/drafts").json()["items"]
    assert item["taskId"] == task["id"] and item["dimensions"] == "1800 × 2400"
    assert item["id"] not in json.dumps(task)
    assert "已处理" in send("6", "生成线稿").json()["reply"]
    plot.assert_called_once()
    for phrase in ("重新生成线稿图", "是的 生成线稿图", "麻烦帮我再出一张线稿吧！", "请生成线稿图。"):
        assert send(phrase, phrase).content == b"jpg bytes"
        assert plot.call_args.args[0] == form
    assert send("view-after", "查看草稿").json() == after
    assert main.task_db.load_all_tasks() == [task]
    assert model.await_count == 2
    answer(model, "改成1850", dw=1850)
    proposal = send("8", "改成1850").json()["reply"]
    assert task["id"] in proposal and "1800 → 1850" in proposal
    assert main.task_db.load_all_tasks() == [task]
    assert "修改记录已保存" in send("apply", approval(proposal)).json()["reply"]
    updated, = main.task_db.load_all_tasks()
    assert updated["id"] == task["id"] and updated["params"]["dw"] == 1850
    assert len(updated["history"]) == 1 and updated["status"] == "待绘制"
    plot.side_effect = lambda _: wx.unbind({"uid": "A"}) or b"jpg bytes"
    assert send("9", "重新生成线稿").status_code == 409
    assert plot.call_args.args[0]["dw"] == 1850
    assert main.task_db.load_all_tasks() == [updated]


def test_binding_identity_and_private_inbox(setup):
    client, user, model, send = setup
    assert "测试销售（A）" in send("bind", client.post(PATH + "/code").json()["command"]).json()["reply"]
    answer(model, "测试客户", dhdw="测试客户")
    send("draft", "测试客户")
    inbox = client.get(PATH + "/drafts").json()
    account = send("query", "查询绑定").json()["reply"]
    assert inbox["bound"] and inbox["account"] in account and "1 份" in account
    assert "测试销售" not in send("other", "查询绑定", peer="b").json()["reply"]
    model.assert_awaited_once()
    user.update(uid="B", name="另一用户")
    other = client.get(PATH + "/drafts").json()
    assert not other["bound"] and not other["items"] and other["account"] == "另一用户（B）"
    missing = client.get(PATH + "/drafts/" + inbox["items"][0]["id"])
    assert missing.status_code == 404 and "查询绑定" in missing.text and "测试销售" not in missing.text


def test_legacy_draft_print_visible_in_drawing_list_and_overview(setup, monkeypatch):
    import main
    client, user, model, send = setup
    monkeypatch.setitem(main.app.dependency_overrides, auth.get_current_user, lambda: user)
    erp = TestClient(main.app)
    send("bind", client.post(PATH + "/code").json()["command"])
    text = "测试客户 单门 870×2120 3号色 右内开 有内包套60 斜包套"
    answer(model, text, dhdw="测试客户", product_name="不锈钢镀铜门", sl="1", door_type="单门", dw=870, dh=2120,
           sel_kx="右开", sel_nk="内开", has_outer=False, has_inner=True, trim_back_in=60, trim_style_inner="斜包套",
           mshd=80, ys="3号色", zmks="平板", fmks="平板", zmls="标配", fmls="标配",
           st_val="标准锁体", sel_hys="可拆卸合页", fingerprint_lock="无")
    assert "必填项已齐" in send("enter", text).json()["reply"]
    item, = client.get(PATH + "/drafts").json()["items"]
    original = client.get(PATH + "/drafts/" + item["id"]).json()
    assert original["taskId"] and erp.get("/api/tasks/overview").json()["today_created"] == 1
    client.app.state.render_weixin_sheet = main._weixin_sheet
    sheet = send("print", "生成线稿")
    assert sheet.content.startswith(b"\xff\xd8")
    task_id = sheet.headers["x-door-task"]
    for query in (task_id, "测试客户", "测试销售"):
        page = erp.get("/api/tasks", params={"status": "待绘制,待修改", "compact": True, "q": query}).json()
        assert page["total"] == page["status_counts"]["待绘制"] == 1
        task, = page["tasks"]
        assert task["id"] == task_id and task["from_weixin"] and task["size"] == "870 x 2120 (门框)"
        assert task["door_type"] == "单门" and "weixin_source" not in task
        assert task["weixin_account"] == "测试销售（A）"
    # Lost SQLite commit after the task was already saved: retry via the same draft.
    for key in ("taskId", "linkedVersion", "syncNote"):
        original.pop(key, None)
    with wx.db() as con:
        con.execute("UPDATE drafts SET content=? WHERE id=?", (json.dumps(original), item["id"]))
    assert send("retry", "生成线稿").headers["x-door-task"] == task_id
    assert erp.get("/api/tasks/overview").json()["today_created"] == 1
    assert client.get(PATH + "/drafts/" + item["id"]).json()["taskId"] == task_id
    client.delete(PATH + "/binding")
    assert not client.get(PATH + "/drafts").json()["bound"]
    assert client.get(PATH + "/drafts").json()["items"][0]["taskId"] == task_id
    client.delete(PATH + "/drafts/" + item["id"])
    assert erp.get("/api/tasks/" + task_id).json()["params"]["ys"] == "3号色"
    assert erp.get("/api/tasks/" + task_id).json()["weixin_account"] == "测试销售（A）"


def test_old_weixin_task_account_requires_matching_link(preview, setup, monkeypatch):
    import main
    client, user, _, send = setup
    task_id = send("sheet", "生成线稿").headers["x-door-task"]
    task = dict(main.task_db.get_task(task_id))
    task.pop("weixin_account")
    monkeypatch.setattr(main.task_db, "load_all_tasks", lambda: [task])
    monkeypatch.setattr(main.task_db, "get_task", lambda _: task)
    monkeypatch.setitem(main.app.dependency_overrides, auth.get_current_user, lambda: user)
    erp = TestClient(main.app)
    result = erp.get("/api/tasks?compact=true").json()["tasks"][0]
    assert result["weixin_account"] == "测试销售（A）" and "weixin_source" not in result
    assert erp.get("/api/tasks/" + task_id).json()["weixin_account"] == "测试销售（A）"
    task["weixin_source"] = "unrelated"
    assert not erp.get("/api/tasks/" + task_id).json()["weixin_account"]


def test_failed_or_stale_sheet_and_effect_do_not_change_task(preview, setup):
    import main
    send, *_ = preview
    original, = main.task_db.load_all_tasks()
    send("offer", "生成效果图")
    send("ok", "确认")
    plot = setup[0].app.state.render_weixin_sheet
    plot.side_effect = RuntimeError("no sheet")
    assert send("fail", "生成线稿").status_code == 503
    plot.side_effect = lambda _: (wx.unbind({"uid": "A"}), b"jpg")[1]
    assert send("stale", "生成线稿").status_code == 409
    assert main.task_db.load_all_tasks() == [original]


@pytest.mark.parametrize("change", [{"status": "待初审"}, {"ref_text": "网页记录"}, {"quote_status": "已报价"}])
def test_never_replace_erp_changes(preview, change):
    import main
    send, _, _, model = preview
    task_id = send("sheet", "生成线稿").headers["x-door-task"]
    main.task_db.update_task(task_id, change)
    original = main.task_db.load_all_tasks()
    answer(model, "改成1850", dw=1850)
    reply = send("edit", "改成1850").json()["reply"]
    assert ("不能覆盖" in reply if "status" in change else "待确认" in reply), reply
    assert send("sheet2", "生成线稿").headers["x-door-sync"] == "ok"
    assert main.task_db.load_all_tasks() == original
    send("new", "新单：改成1850")
    assert task_id not in send("view", "查看草稿").json()["reply"]
    assert main.task_db.load_all_tasks() == original


@pytest.mark.parametrize("historical", [False, True])
def test_erp_deletion_closes_active_draft_and_offers(preview, setup, quotes, historical):
    import main
    send, render, _, _ = preview
    task_id = send("sheet", "生成线稿").headers["x-door-task"]
    send("offer", "单价1200元/平")
    if historical:
        main.task_db.delete_task(task_id)
    else:
        main.delete_task(task_id, setup[1])
    assert "ERP 删除" in send("save", "确认报价").json()["reply"]
    assert "ERP 删除" in send("sheet2", "生成线稿").json()["reply"]
    assert "杭州张老板" not in send("recent", "最近订单").json()["reply"]
    assert not setup[0].get(PATH + "/drafts").json()["items"]
    assert not main.task_db.load_all_tasks() and not quotes.get_all()
    render.assert_not_called()
    pricing.jpeg.assert_not_called()


def test_delete_one_task_does_not_drop_other_drafts(preview, setup):
    import main
    send, _, _, model = preview
    old = send("sheet", "生成线稿").headers["x-door-task"]
    add_single_door(send, model, "杭州张老板")
    main.delete_task(old, setup[1])
    recent = send("recent", "最近订单").json()["reply"]
    assert "870×2120" in recent and "1800×2400" not in recent
    assert "870" in send("view", "查看草稿").json()["reply"]
    active_id = send("new-sheet", "生成线稿").headers["x-door-task"]
    send("render", "生成效果图")
    main.delete_task(active_id, setup[1])
    assert "ERP 删除" in send("confirm", "确认").json()["reply"]
    preview[1].assert_not_called()


def test_erp_delete_during_print_prevents_stale_reply(preview, setup):
    import main
    send, *_ = preview
    task_id = send("sheet", "生成线稿").headers["x-door-task"]
    setup[0].app.state.render_weixin_sheet.side_effect = lambda _: main.delete_task(task_id, setup[1]) and b"obsolete"
    assert send("printing", "重新生成线稿").status_code == 409
    assert not main.task_db.load_all_tasks()
    assert not setup[0].get(PATH + "/drafts").json()["items"]


def test_missing_erp_store_is_not_a_delete(preview, setup, monkeypatch, tmp_path):
    send, *_ = preview
    send("sheet", "生成线稿")
    with monkeypatch.context() as m:
        m.setattr(wx.weixin_tasks, "TASKS_DB_FILE", tmp_path / "offline.json")
        assert send("missing-erp", "查看草稿").status_code == 503
    assert "杭州张老板" in send("recovered", "查看草稿").json()["reply"]


@pytest.fixture
def legacy_preview(setup, monkeypatch, request):
    # Simulate a pre-upgrade complete draft whose ERP task has not been created.
    with monkeypatch.context() as patch:
        patch.setattr(wx, "sync_drawing", lambda *args: None)
        return request.getfixturevalue("preview")


def test_manual_import_shares_link_and_rejects_other_users_or_stale_forms(legacy_preview, setup):
    import main
    from fastapi import HTTPException
    client, user, _, send = setup
    item, = client.get(PATH + "/drafts").json()["items"]
    draft = client.get(PATH + "/drafts/" + item["id"]).json()
    req = main.TaskCreateRequest(params=wx.review(draft["fields"], []).form,
                                 weixin={"id": item["id"], "turn": draft["turn"]})
    with pytest.raises(HTTPException) as error:
        main.create_task(req, {"uid": "B"})
    assert error.value.status_code == 404
    with pytest.raises(HTTPException) as error:
        main.create_task(req.model_copy(update={"weixin": req.weixin.model_copy(update={"turn": 1})}), user)
    assert error.value.status_code == 409
    saved = main.create_task(req, user)
    assert saved["weixin_account"] == "测试销售（A）"
    assert send("sheet", "生成线稿").headers["x-door-task"] == saved["id"]
    with pytest.raises(HTTPException) as error:
        main.create_task(req, user)
    assert error.value.status_code == 409
    assert len(main.task_db.load_all_tasks()) == 1


def test_drawing_intents_do_not_swallow_edits_or_negations():
    for text in ("新单", "宽改成1850，再生成线稿", "先别生成线稿图", "不要生成效果图",
                 "取消订单", "把线稿图和效果图都发我", "确认生成效果图？", "是的", "确认"):
        assert wx.drawing_request(text) not in {"sheet", "confirm"}
    assert wx.drawing_request("生成效果图！") == "effect"
    assert wx.drawing_request("是的，生成效果图") == "effect"


@pytest.fixture
def preview(setup, monkeypatch, tmp_path):
    client, _, model, send = setup
    for name in ("TEMP_DIR", "RESULTS_DIR", "THUMB_DIR"):
        directory = tmp_path / name
        directory.mkdir()
        monkeypatch.setattr(storage, name, str(directory))
    monkeypatch.setattr(effect, "RESULTS_DIR", storage.RESULTS_DIR)
    monkeypatch.setattr(database, "RENDER_BACKUP_DIR", str(tmp_path / "backup"))
    for name in ("tasks", "model_configs", "assets"):
        monkeypatch.setattr(effect.render_db, name, database.JsonTable(str(tmp_path / (name + ".json")), []))
    effect.render_db.create_model_config({"name": "测试渲染", "apiKey": "unit-test"})
    output = io.BytesIO()
    Image.new("RGB", (64, 48), "white").save(output, format="PNG")
    png = output.getvalue()
    provider = Mock()
    provider.render.return_value = {"images": [{"type": "b64_json", "src": base64.b64encode(png).decode()}]}
    monkeypatch.setattr(service, "get_provider", lambda _: provider)
    client.app.state.render_weixin_side = Mock(return_value=png)
    client.app.state.render_weixin_order = Mock(return_value=b"composite")
    send("bind", client.post(PATH + "/code").json()["command"])
    assert "暂无" in send("none", "生成效果图").json()["reply"]
    answer(model, "杭州张老板", dhdw="杭州张老板")
    send("first", "杭州张老板")
    assert "颜色" in send("missing", "生成效果图").json()["reply"]
    text = "对开门 1800×2400 2号色"
    answer(model, text, product_name="不锈钢镀铜门", sl="1", door_type="对开门", dw=1800, dh=2400,
           sel_kx="右开", sel_nk="外开", has_outer=False, mshd=90, ys="2号色", zmks="平板", fmks="平板",
           zmls="标配", fmls="标配", st_val="霸王锁体", sel_hys="三维可调合页", fingerprint_lock="无")
    assert "必填项已齐" in send("second", text).json()["reply"]
    return send, provider.render, client.app.state.render_weixin_side, model


def material(tmp_path, category, name, tags=()):
    path = tmp_path / (name + ".png")
    Image.new("RGB", (32, 32), "red").save(path)
    return effect.render_db.create_asset({"category": category, "name": name, "tags": list(tags),
                                          "filePath": str(path)})


def test_order_material_color_reaches_provider_and_matches_only_exact_code(preview, tmp_path, monkeypatch):
    send, render, _, model = preview
    for name in ("2", "5号色", "12.5号色"):
        material(tmp_path, "颜色", name)
    color = material(tmp_path, "颜色", "2.5")
    handle = material(tmp_path, "拉手", "新标配拉手", ["标配"])
    answer(model, "颜色改为2.5号色", ys="2.5号色")
    confirm_change(send, "color", "颜色改为2.5号色")
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "effect")
    offer = send("offer", "生成效果图").json()["reply"]
    assert "颜色「2.5」" in offer and "拉手「新标配拉手」" in offer and "未匹配" in offer, offer
    render.assert_not_called()
    assert send("ok", "确认").content.startswith(b"\xff\xd8")
    req = render.call_args.args[0]
    assert [r["filePath"] for r in req.all_references] == [color["filePath"], handle["filePath"]]
    assert [r["targetRole"] for r in req.assets] == ["panel", "hardware"]
    assert "图2：颜色" in req.prompt and "整门金属面" in req.prompt and "不含五金和玻璃" in req.prompt
    assert "图3：" in req.prompt and req.labeled_prompt
    assert "新标配拉手" not in str(model.call_args)


def test_order_material_changed_after_offer_stops_render(preview, tmp_path):
    send, render, line, _ = preview
    color = material(tmp_path, "颜色", "2号色")
    assert "素材库：颜色「2号色」" in send("offer", "生成效果图").json()["reply"]
    Image.new("RGB", (32, 32), "blue").save(color["filePath"])
    assert "已变更" in send("ok", "确认").json()["reply"]
    line.assert_not_called()
    render.assert_not_called()


def test_order_material_duplicates_and_missing_files_are_not_guessed(preview, tmp_path):
    send, render, _, _ = preview
    material(tmp_path, "颜色", "2号色")
    material(tmp_path, "颜色", "2")
    effect.render_db.create_asset({"name": "平板", "category": "门扇款式", "filePath": str(tmp_path / "missing.png")})
    offer = send("offer", "生成效果图").json()["reply"]
    assert "同名素材" in offer and "文件失效" in offer and "只按订单文字" in offer, offer
    render.assert_not_called()
    send("ok", "确认")
    assert not render.call_args.args[0].assets


def test_order_material_manual_swatch_preserves_other_library_parts(preview, tmp_path):
    send, render, _, _ = preview
    material(tmp_path, "颜色", "2号色")
    handle = material(tmp_path, "拉手", "标配拉手")
    offer = send("offer", "按这个颜色生成效果图", images=[sample_image()]).json()["reply"]
    assert "色板重新渲染" in offer and "标配拉手" in offer and "颜色「2号色」" not in offer, offer
    send("ok", "确认")
    manual, hardware = render.call_args.args[0].all_references
    assert manual["originalName"] == "wechat-color.jpg" and hardware["assetId"] == handle["id"]


def test_order_material_design_reference_keeps_image_number(preview, tmp_path):
    send, render, _, _ = preview
    material(tmp_path, "门扇款式", "平板")
    color = material(tmp_path, "颜色", "2号色")
    offer = send("offer", "参考图：门扇", images=[sample_image()]).json()["reply"]
    assert "颜色「2号色」" in offer and "门扇款式「平板」" not in offer, offer
    send("ok", "确认")
    req = render.call_args.args[0]
    assert "图2：门扇款式" in req.prompt and "图3：颜色" in req.prompt
    assert req.all_references[1]["assetId"] == color["id"]


def test_edit_uses_previous_result_once_and_preserves_order(preview):
    send, render, line, _ = preview
    assert "还没有" in send("no", "修改效果图：铜色深一点").json()["reply"]
    send("preview", "生成效果图")
    send("go", "确认")
    first = render.call_args.args[0]
    offer = send("edit", "修改效果图：铜色深一点").json()["reply"]
    assert "铜色深一点" in offer and "可能产生费用" in offer
    render.assert_called_once()
    assert send("approve", "确认").content.startswith(b"\xff\xd8")
    second = render.call_args.args[0]
    assert second.line_art == first.line_art and second.style_reference["role"] == "previous"
    assert "铜色深一点" in second.prompt and "图2" in second.prompt
    send("approve", "确认")
    assert send("again", "查看效果图").content.startswith(b"\xff\xd8")
    assert "2号色" in send("summary", "查看草稿").json()["reply"]
    assert render.call_count == 2 and line.call_count == 1


@pytest.mark.parametrize(("text", "decision"), [
    ("门扇的线条太粗了 改细一点", {"tool": {"name": "clarify", "target": {}}}),
    ("线条再细一点，其他地方不要改", {"tool": {"name": "edit"}}),
    ("门扇的线条太粗了 改细一点", {"fields": {"zmks": {"quote": "改细一点", "value": "细线条"}}}),
    ("效果图门扇的线条太粗了 改细一点", {"tool": {"name": "effect"}}),
    ("把中间做得更通透，四周保持原样", {"tool": {"name": "edit"}}),
    ("中间的装饰再收敛一些", {"drawing": "edit"}),
])
@pytest.mark.parametrize("agent_mode", [False, True])
def test_visual_followup_after_delivery_reuses_order_image(preview, setup, text, decision, agent_mode, monkeypatch):
    import main
    send, render, line, model = preview
    before = main.task_db.load_all_tasks()
    send("start", "生成正面效果图订单")
    ticket = send("confirm", "确认", auto_delivery=True).json()["delivery"]
    assert send("delivered", "", delivery=ticket).content == b"composite"
    first = render.call_args.args[0]
    if agent_mode:
        monkeypatch.delenv("WEIXIN_AGENT_MODE")
    payload = {"fields": {}, "questions": [], **decision}
    model.return_value = {"choices": [{"message": {"content": json.dumps(payload)}}]}
    needs_revision = agent_mode and (decision.get("fields") or decision.get("tool", {}).get("name") in {"clarify", "effect"})
    if needs_revision:
        # Only a revised model decision can select edit. The old route used keywords.
        model.side_effect = [model.return_value, {"choices": [{"message": {"content": '{"tool":{"name":"edit"}}'}}]}]
    reply = send("request", text).json()["reply"]
    assert "杭州张老板" in reply and "修改正面效果图" in reply and text in reply and "确认" in reply, reply
    assert "最近订单" not in reply
    messages = model.call_args.kwargs["json"]["messages"]
    context = dialogue_context(model)
    assert context["render"] == {"previousMode": "front", "followingImage": True}
    if needs_revision:
        assert "error" in context["agent"]["observations"][-1]
    assert "base64" not in str(messages)
    render.assert_called_once()
    assert send("accept", "确认").content == b"composite"
    assert render.call_count == 2 and line.call_count == 1
    request = render.call_args.args[0]
    assert request.style_reference["role"] == "previous" and request.line_art == first.line_art
    assert text in request.prompt and "未指定的部分保持图2不变" in request.prompt
    assert main.task_db.load_all_tasks() == before


def test_visual_followup_does_not_guess_side_or_borrow_other_draft(preview):
    send, render, _, model = preview
    send("start", "生成双面效果图订单")
    assert send("confirm", "确认").content == b"composite"
    tool_reply(model, "edit")
    question = send("ask", "门扇的线条太粗了，改细一点").json()["reply"]
    assert "指定改哪一面" in question, question
    reply = send("back", "反面的线条改细一点").json()["reply"]
    assert "修改反面效果图" in reply and "共 1 张" in reply
    send("no", "取消")
    tool_reply(model, "clarify")
    reply = send("vague", "这张看起来还是差点意思").json()["reply"]
    assert "刚才那张效果图" in reply and "最近订单" not in reply
    tool_reply(model, "edit")
    for text in ("先别改效果图", "如果把门扇的线条改细一点", "生产门框宽改为1850"):
        assert "可能产生费用" not in send(text, text).json()["reply"]
    add_single_door(send, model)
    tool_reply(model, "edit")
    assert "没有可修改的图" in send("other", "门扇的线条太粗了 改细一点").json()["reply"]
    assert "render" not in json.loads(json.loads(model.call_args.kwargs["json"]["messages"][1]["content"])["context"])
    assert render.call_count == 2


@pytest.fixture
def quotes(setup, monkeypatch, tmp_path):
    import main
    from quote_database import QuoteDatabaseManager
    manager = QuoteDatabaseManager(str(tmp_path / "quotes.json"), str(tmp_path / "q-backups"))
    monkeypatch.setattr(main, "quote_db", manager)
    monkeypatch.setattr(pricing, "quote_db", manager)
    monkeypatch.setattr(pricing.accessory_db, "get_all", lambda: [])
    setup[0].app.state.save_weixin_quote = main._save_weixin_quote
    setup[0].app.state.weixin_task_matches = main._weixin_task_matches
    setup[0].app.state.weixin_trim_metrics = main.app.state.weixin_trim_metrics
    monkeypatch.setattr(pricing, "jpeg", Mock(return_value=b"quote-jpeg"))
    return manager


def add_single_door(send, model, customer="王老板", width=870):
    text = f"{customer}，单门 {width}×2120，右内开，3号色"
    answer(model, text, dhdw=customer, door_type="单门", dw=width, dh=2120, sl="1", product_name="不锈钢镀铜门",
           sel_kx="右开", sel_nk="内开", has_outer=False, has_inner=False, mshd=80, ys="3号色",
           zmks="平板", fmks="平板", zmls="标配", fmls="标配", st_val="标准锁体",
           sel_hys="可拆卸合页", fingerprint_lock="无")
    assert "必填项已齐" in send("new-" + text, "新单：" + text).json()["reply"]


def test_named_switch_print_reprice_and_retrieve(preview, quotes, setup):
    send, render, _, model = preview
    add_single_door(send, model)
    model.reset_mock()
    task_id = send("line", "王老板的订单线稿图").headers["x-door-task"]
    assert setup[0].app.state.render_weixin_sheet.call_args.args[0]["dw"] == 870
    assert "2400 元" in send("offer", "王老板该报价 1200/平").json()["reply"]
    assert send("save", "确认报价").headers["x-door-quote"] == "1"
    repeated = send("reprint", "生成线稿")
    assert repeated.headers["x-door-sync"] == "ok" and repeated.headers["x-door-task"] == task_id
    other = send("zhang", "生成杭州张老板的报价单 单价1500").json()["reply"]
    assert "杭州张老板" in other and "1800 × 2400" in other and "6480 元" in other and "王老板" not in other
    assert send("ok", "确认报价").headers["x-door-quote"] == "2"
    assert send("wang", "王老板的单门生成订单线稿图，带正面效果图的！").json()["reply"].count("需渲染正面") == 1
    assert send("get", "生成之前输入的杭州张老板的报价单的图").headers["x-door-quote"] == "2"
    assert "王老板" in send("back", "切换到王老板").json()["reply"]
    assert "未调用" in send("no", "确认生成效果图").json()["reply"]
    assert send("again", "查看报价单").headers["x-door-quote"] == "1"
    assert len(quotes.get_all()) == 2
    assert quotes.get_by_id(1)["doorGroups"][0]["taskId"] == task_id
    assert quotes.get_by_id(2)["customerName"] == "杭州张老板"
    model.assert_not_awaited()
    render.assert_not_called()


def test_recover_old_processed_note_and_linked_quote(preview, quotes):
    send, *_ = preview
    send("line", "生成线稿")
    send("offer", "单价1000")
    send("ok", "确认报价")
    with wx.db() as con:
        old = json.loads(con.execute("SELECT content FROM drafts").fetchone()[0])
        old["syncNote"] = "ERP 已处理，微信修改未覆盖原任务，请在网页核对。"
        con.execute("UPDATE drafts SET content=?", (json.dumps(old),))
        con.execute("DELETE FROM quote_offers")
    assert send("copy", "杭州张老板的报价单图片").headers["x-door-quote"] == "1"
    assert "5184 元" in send("change", "杭州张老板改报价 1200/平").json()["reply"]
    assert send("save", "确认报价").headers["x-door-quote"] == "2"
    assert quotes.get_by_id(1)["doorGroups"][0]["items"][0]["unitPrice"] == 1000


def test_multiple_or_unknown_customers_do_not_use_active_order(preview, quotes, setup):
    send, _, _, model = preview
    add_single_door(send, model, "杭州张老板")
    listing = send("list", "最近订单").json()["reply"]
    assert "870×2120" in listing and "1800×2400" in listing
    ids = [item["id"][:8] for item in setup[0].get(PATH + "/drafts").json()["items"]]
    assert "多份订单" in send("many", "生成杭州张老板的报价单 单价1500").json()["reply"]
    assert "870" in send("still", "查看草稿").json()["reply"]
    assert "6480 元" in send("choose", f"#{ids[1]} 报价 单价1500").json()["reply"]
    assert "未找到" in send("other", "没录过的客户报价单 单价1300").json()["reply"]
    assert "没有有效" in send("no", "确认报价").json()["reply"]
    assert "未找到" in send("wrong", "切换到不存在的订单").json()["reply"]
    assert "870" in send("kind", "切换到杭州张老板的单门").json()["reply"]
    assert not quotes.get_all()


def test_history_scoped_to_binding_and_stale_forms_cannot_be_quoted(preview, quotes, setup):
    send, _, _, model = preview
    send("line", "生成线稿")
    send("price", "单价1000")
    send("save", "确认报价")
    answer(model, "改宽1850", dw=1850)
    send("diff", "改宽1850")
    assert "不一致" in send("bad", "杭州张老板报价单价1000").json()["reply"]
    client, user, *_ = setup
    wx.unbind(user)
    send("rebind", client.post(PATH + "/code").json()["command"])
    assert "杭州张老板" not in send("recent", "最近草稿").json()["reply"]
    assert "杭州张老板" in send("shared", "最近订单").json()["reply"]
    other = send("other", "查看杭州张老板的报价单")
    assert "没有可直接取回" in other.json()["reply"] and "x-door-quote" not in other.headers
    assert "1000 元" not in other.json()["reply"] and "4320 元" not in other.json()["reply"]
    assert len(quotes.get_all()) == 1


def tool_reply(model, name, **args):
    payload = {"fields": {}, "questions": [], "tool": {"name": name, **args}}
    model.return_value = {"choices": [{"message": {"content": json.dumps(payload)}}]}


def decision(**values):
    return {"choices": [{"message": {"content": json.dumps({"fields": {}, **values})}}]}


def dialogue_context(model):
    payload = model.call_args.kwargs["json"]["messages"][-1]["content"]
    context = json.loads(payload)["context"]
    return json.loads(context) if isinstance(context, str) else context


def dialogue_turns(model):
    messages = model.call_args.kwargs["json"]["messages"]
    assert messages[0]["role"] == "system" and messages[-1]["role"] == "user"
    turns = messages[1:-1]
    assert [m["role"] for m in turns] == ["user","assistant"] * (len(turns)//2)
    return turns


def test_cross_workflow_progress_tracks_returned_files_not_requested_actions(preview, setup, quotes, monkeypatch):
    send, render, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "sheet", target={"customer":"林虹"})
    assert send("line", "林虹那套给个线稿").content == b"jpg"
    tool_reply(model, "price")
    assert "每平方米" in send("ask", "顺路把费用也核一下").json()["reply"]
    ctx = dialogue_context(model)["agent"]
    assert [item["kind"] for item in ctx["progress"]["returned"]] == ["sheet"]
    assert "线稿图片" in dialogue_turns(model)[-1]["content"]
    assert "待确认" in send("amount", "1360").json()["reply"]
    tool_reply(model, "chat", answer="可以，先把细节核清楚。")
    send("side", "先不动，说说现在到哪儿了")
    assert dialogue_context(model)["agent"]["progress"]["quote"] == "试算待确认"
    assert not quotes.get_all()
    assert send("save", "确认报价").content == b"quote-jpeg"
    tool_reply(model, "render", layout="front")
    reply = send("idea", "这家正面照黄昏的感觉走一版").json()["reply"]
    assert "确认" in reply and not render.called
    assert "报价单图片" in dialogue_turns(model)[-1]["content"]
    ticket = send("go", "确认", auto_delivery=True).json()["delivery"]
    with wx.db() as con:
        row = con.execute("SELECT * FROM drafts WHERE active=1").fetchone()
        board = wx.work.progress(con, row["generation"], row)
        assert board["render"] == "等待取图"
        assert [item["kind"] for item in board["returned"]] == ["quote","sheet"]
    assert send("fetch", "", delivery=ticket).content == b"composite"
    with wx.db() as con:
        con.execute("UPDATE agent_turns SET created=0")
        con.execute("UPDATE agent_outputs SET created=created-86400")
    tool_reply(model, "edit")
    reply = send("next-day", "昨天那张高光收一收").json()["reply"]
    board = dialogue_context(model)["agent"]["progress"]
    assert [item["kind"] for item in board["returned"]] == ["render","quote","sheet"]
    assert not dialogue_turns(model) and ticket not in str(board)
    assert "确认" in reply and render.call_count == 1 and len(quotes.get_all()) == 1, reply


@pytest.mark.parametrize("reset", ["change","clear","expire"])
def test_progress_expires_and_never_survives_an_order_revision(preview, setup, monkeypatch, reset):
    import main
    send, _, _, model = preview
    task = web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "sheet", target={"customer":"林虹"})
    assert send("line", "林虹那套给个线稿").content == b"jpg"
    if reset == "change":
        main.task_db.update_task(task["id"], {"params": {**task["params"], "dw":1930}})
    elif reset == "clear":
        send("reset", "清空对话记忆")
    else:
        with wx.db() as con:
            con.execute("UPDATE agent_outputs SET created=0")
    tool_reply(model, "chat", answer="还要核对哪些细节？")
    send("check", "刚才给我看过什么")
    assert "returned" not in dialogue_context(model)["agent"]["progress"]
    with wx.db() as con:
        assert not con.execute("SELECT 1 FROM agent_outputs").fetchone()


def test_progress_is_private_even_on_the_same_shared_task(preview, setup, monkeypatch):
    send, render, _, model = preview
    web_drawing(setup)
    bind_colleague(setup, monkeypatch)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "sheet", target={"customer":"林虹"})
    assert send("line", "林虹的线稿").content == b"jpg"
    tool_reply(model, "open", target={"customer":"张老板"})
    assert "杭州张老板" in send("back", "看看张老板那一樘").json()["reply"]
    for peer in ("a", "b"):
        model.side_effect = [decision(inspect=[{"kind":"progress", "target":{"customer":"林虹"}}]),
                             decision(tool={"name":"chat","answer":"需要再核对哪部分？"})]
        send("progress", "林虹那边到哪一步了", peer=peer)
        context = dialogue_context(model)
        assert "张老板" not in str(context) and not dialogue_turns(model)
        result = context["agent"]["observations"][0]["progress"]
        assert ("returned" in result) == (peer == "a")
    render.assert_not_called()


def test_clarification_is_given_to_the_field_extractor_without_reusing_old_values(preview, setup, monkeypatch):
    send, _, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    send("reset", "新单")
    tool_reply(model, "clarify", answer="请补充门框的总宽和总高")
    assert "门框的总宽" in send("ask", "我这个是净空 1800，要记哪两个尺寸").json()["reply"]
    model.side_effect = [decision(tool={"name":"intake"}),
                         decision(orderIntent="update", fields={"dw":{"value":1950,"quote":"1950"},
                                                                "dh":{"value":2600,"quote":"2600"},
                                                                "light_w":{"value":1800,"quote":"净空 1800"}})]
    send("follow", "1950 和 2600")
    related = dialogue_context(model)["recentDialogue"]
    assert "门框的总宽" in related[-1]["answer"] and "杭州" not in str(related)
    with wx.db() as con:
        fields = wx.weixin_agent.fields(con.execute("SELECT * FROM drafts WHERE active=1").fetchone())
        assert fields["dw"] == 1950 and fields["dh"] == 2600 and "light_w" not in fields


@pytest.mark.parametrize("switch_goal", [False, True])
def test_ambiguous_selection_restores_goal_once_but_not_authority(preview, setup, quotes, monkeypatch, switch_goal):
    send, render, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "sheet", target={"customer":"林红"})
    assert "相近候选" in send("ambiguous", "林红那个给我个线稿").json()["reply"]
    tool_reply(model, "price" if switch_goal else "sheet", target={"pick":1})
    response = send("which", "第一个，先算钱" if switch_goal else "第一个")
    assert dialogue_context(model)["agent"]["lastTasks"]["goal"] == "sheet"
    if switch_goal:
        assert "每平方米" in response.json()["reply"]
    else:
        assert response.content == b"jpg", response.content[:200]
    tool_reply(model, "chat", answer="还有其他要求吗？")
    send("another", "讨论下工艺")
    assert "goal" not in dialogue_context(model)["agent"]["lastTasks"]
    assert not quotes.get_all() and not render.called


def test_repair_explains_rejected_shape_without_replaying_untrusted_data(preview, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.side_effect = [
        decision(tool={"name":"render", "appearance":{"ys":"不能照抄"}, "alien":"秘密内容"}),
        decision(tool={"name":"clarify", "answer":"你倾向哪种质感"}),
    ]
    assert "倾向" in send("rethink", "这回再细腻些").json()["reply"]
    feedback = dialogue_context(model)["agent"]["observations"][-1]
    assert feedback["attempt"] == {"name":"render", "arguments":["appearance"]}
    assert "不能照抄" not in str(feedback) and "秘密内容" not in str(feedback) and "alien" not in str(feedback)
    assert not render.called


def test_model_can_point_out_the_rate_in_a_long_brief(preview, setup, quotes, monkeypatch):
    send, _, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "price", target={"customer":"林虹"}, unitPrice=1320, evidence="每平方一千三百二十")
    reply = send("rate", "林虹那樘，高度2980的，门体咱们先拿每平方一千三百二十核一核").json()["reply"]
    assert "1320 元/㎡" in reply and "待确认" in reply and not quotes.get_all(), reply
    tool_reply(model, "price", unitPrice=2980, evidence="每平方2980")
    reply = send("wrong", "2980是门高，不是价格").json()["reply"]
    assert "待确认" not in reply and not quotes.get_all()


def test_same_day_outputs_require_disambiguation_then_allow_explicit_customer(preview, setup, monkeypatch):
    send, render, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    for label in ("杭州张老板", "台州林虹"):
        tool_reply(model, "render", target={"customer":label}, layout="front")
        assert "确认" in send("idea-"+label, f"{label}试一版正面").json()["reply"]
        assert send("start-"+label, "确认").content == b"composite"
    with wx.db() as con:
        con.execute("UPDATE agent_outputs SET created=created-86400")
    tool_reply(model, "edit")
    reply = send("which", "昨天那张高光收一收").json()["reply"]
    assert "多单" in reply and "林虹" in reply and "张老板" in reply
    assert render.call_count == 2
    tool_reply(model, "edit", target={"customer":"张老板","day":"昨天","result":"render"})
    reply = send("that", "张老板昨天那份，高光收一收").json()["reply"]
    assert "张老板" in reply and "林虹" not in reply and "确认" in reply, reply
    assert render.call_count == 2
    tool_reply(model, "open", target={"day":"昨天","result":"sheet"})
    assert "没有找到" in send("wrong-kind", "找昨天返回的线稿").json()["reply"]


def test_unsuccessful_attempt_is_context_only_and_cannot_authorize(preview, setup, quotes, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.side_effect = TimeoutError()
    text = "在门正中间试试云纹，外圈留白"
    assert "超时" in send("broken", text).json()["reply"]
    model.side_effect = None
    tool_reply(model, "clarify", answer="外圈需要留多宽？")
    assert "留多宽" in send("retry", "刚才那个接着说").json()["reply"]
    turns = dialogue_turns(model)
    assert text == turns[-2]["content"] and "未执行" in turns[-1]["content"]
    send("misfire", "确认")
    assert not render.called and not quotes.get_all()


def test_cross_order_consultation_does_not_leak_into_active_order(preview, setup, monkeypatch):
    send, _, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "chat", answer="这类门用窄边框更轻盈。")
    send("aside", "林虹那款适合窄边框吗")
    assert "杭州" not in str(dialogue_context(model))
    send("back", "手头这单呢")
    assert "杭州张老板" in str(dialogue_context(model))
    assert "林虹" not in str(dialogue_turns(model))


def test_long_interruption_keeps_prior_order_within_same_memory_budget(preview, setup, monkeypatch):
    send, _, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "clarify", answer="中间这块要压暗还是提亮？")
    send("a", "面板层次需要再看看")
    tool_reply(model, "open", target={"customer":"林虹"})
    assert "台州林虹" in send("b", "核对林虹的单子").json()["reply"]
    tool_reply(model, "chat", answer="边框可以跟门套统一。")
    for i in range(9):
        send(f"b-{i}", f"方案{i}还有其他建议吗")
        assert "压暗" not in str(dialogue_turns(model))
    tool_reply(model, "open", target={"previous":True})
    assert "杭州张老板" in send("return", "回到上一单").json()["reply"]
    tool_reply(model, "chat", answer="可以先看一下压暗后的层次。")
    send("resume", "你之前问我的那个，我觉得压暗会好些")
    history = str(dialogue_turns(model))
    assert "中间这块" in history and "边框可以" not in history, history
    with wx.db() as con:
        assert con.execute("SELECT count(*) FROM agent_turns").fetchone()[0] <= 8


def test_semantic_sheet_and_visual_edit_survive_an_unrelated_lookup(preview, setup, monkeypatch):
    import main
    send, render, _, model = preview
    task = web_drawing(setup)
    before = main.task_db.get_task(task["id"])
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "sheet", target={"customer":"林虹"})
    assert send("outline", "林虹那樘来张黑白的，正背都要").content == b"jpg"
    tool_reply(model, "render", layout="front")
    assert "确认" in send("colored", "再试试做出来的样子").json()["reply"]
    assert send("start", "确认").content == b"composite"
    model.return_value = decision(tool={"name":"lookup"}, lookup=["dh"])
    assert "2980" in send("interrupt", "顺便看一眼高度").json()["reply"]
    tool_reply(model, "edit")
    reply = send("again", "中间那块显得有些闷，通透一点").json()["reply"]
    assert "修改正面效果图" in reply and "通透一点" in reply and "确认" in reply, reply
    assert not dialogue_context(model)["render"]["followingImage"]
    assert render.call_count == 1 and main.task_db.get_task(task["id"]) == before
    tool_reply(model, "sheet")
    assert send("negative", "暂不出线稿").headers["content-type"].startswith("application/json")
    assert setup[0].app.state.render_weixin_sheet.call_count == 1


@pytest.mark.parametrize("repeat", [False, True])
def test_brain_linked_steps_follow_the_referenced_customer(preview, setup, quotes, monkeypatch, repeat):
    send, render, side, model = preview
    web_drawing(setup)
    web_drawing(setup, "钱国军", 2200)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    target = {"customer": "林虹"}
    steps = [
        {"text": "林虹那边每平1360报价", "tool": {"name": "price", "unitPrice": 1360, "target": target}},
        {"text": "钱国军给张线稿", "tool": {"name": "sheet", "target": {"customer": "钱国军"}}},
        {"text": "再给前面那家试个浅灰的正面", "tool": {"name": "render", "layout": "front",
                                                       "appearance": {"ys": "浅灰"}}},
    ]
    if repeat:
        steps[2]["tool"]["target"] = target
    else:
        steps[2]["sameAs"] = 1
        steps[2]["tool"] = {"name": "front"}
    model.return_value = decision(steps=steps)
    reply = send("linked", "，".join(step["text"] for step in steps)).json()["reply"]
    assert "1360" in reply and "浅灰" in reply, reply
    assert not render.called and not quotes.get_all()
    price, sheet, art = re.findall(r"「([^」]+ \d{6})」", reply)
    assert send("linked-sheet", sheet).content == b"jpg"
    assert setup[0].app.state.render_weixin_sheet.call_args.args[0]["dhdw"] == "钱国军"
    assert send("linked-art", art).content == b"composite"
    assert side.call_args.args[0]["dhdw"] == "台州林虹"
    assert steps[2]["text"] in render.call_args.args[0].prompt
    assert "钱国军" not in render.call_args.args[0].prompt
    assert not quotes.get_all()
    assert send("linked-price", price).headers["x-door-quote"] == "1"
    assert quotes.get_by_id(1)["customerName"] == "台州林虹"


@pytest.mark.parametrize("origin,link,tool", [
    ("tasks", 1, {"name": "sheet"}), ("open", 1, {"name": "tasks"}),
    ("open", 1, {"name": "sheet", "target": {"customer": "乙厂"}}),
    ("open", 2, {"name": "sheet"}), ("open", 3, {"name": "sheet"}),
    ("open", True, {"name": "sheet"}),
])
def test_brain_linked_steps_reject_invalid_references(origin, link, tool):
    with pytest.raises((door_intake.InvalidDecision, ValueError)):
        wx.brain.parts("核对一下，乙厂出图", [
            {"text": "核对一下", "tool": {"name": origin}},
            {"text": "乙厂出图", "tool": tool, "sameAs": link},
        ])


def test_brain_linked_steps_conflicting_names_block_whole_plan(preview, setup, quotes, monkeypatch):
    send, render, side, model = preview
    web_drawing(setup)
    web_drawing(setup, "钱国军", 2200)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.return_value = decision(steps=[
        {"text": "林虹每平1360报价", "tool": {"name": "price", "unitPrice": 1360, "target": {"customer": "林虹"}}},
        {"text": "钱国军给张线稿", "tool": {"name": "sheet"}, "sameAs": 1},
    ])
    reply = send("wrong-link", "林虹每平1360报价，钱国军给张线稿").json()["reply"]
    assert "未执行" in reply, reply
    with wx.db() as con:
        assert not con.execute("SELECT 1 FROM agent_jobs").fetchone()
    assert not render.called and not side.called and not quotes.get_all()


def test_brain_focus_keeps_background_out_of_preview_and_edit(preview, quotes, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.return_value = decision(tool={"name": "lookup"}, lookup=["dh"])
    reply = send("only-read", "效果图和报价单上写的高度是多少").json()["reply"]
    assert "2400" in reply, reply
    tool_reply(model, "render", layout="front", appearance={"ys": "浅灰"}, instruction="正面想看浅灰的")
    reply = send("only-render", "报价单先不动，正面想看浅灰的").json()["reply"]
    assert "确认" in reply and "浅灰" in reply and not render.called, reply
    assert send("accept-render", "确认").content == b"composite"
    prompt = render.call_args.args[0].prompt
    assert "正面想看浅灰的" in prompt and "报价单先不动" not in prompt
    tool_reply(model, "edit", instruction="把高光再收一点")
    reply = send("only-edit", "不要改报价单，把高光再收一点").json()["reply"]
    assert "把高光再收一点" in reply and "不要改报价单" not in reply and "确认" in reply, reply
    assert render.call_count == 1 and not quotes.get_all()


def test_brain_focus_price_respects_full_customer_and_no_image_work(preview, setup, quotes, monkeypatch):
    send, render, side, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "price", target={"customer": "林虹"}, instruction="这樘按每平1520先算一下", unitPrice=1520)
    reply = send("only-price", "林虹的效果图不要改，这樘按每平1520先算一下").json()["reply"]
    assert "台州林虹" in reply and "1520" in reply and "确认报价" in reply, reply
    assert not quotes.get_all() and not render.called and not side.called


@pytest.mark.parametrize("name,text,part", [
    ("render", "不要生成效果图", "生成效果图"), ("price", "1,500元/平", "500元/平"),
    ("price", "单价1， 500元/平", "单价1"), ("edit", "再浅些", "再深些"),
    ("revise", "先讨论，宽改成1800", "宽改成1800"), ("quote_edit", "先讨论，去掉第一项", "去掉第一项"),
])
def test_brain_focus_rejects_cropped_or_rewritten_requests(name, text, part):
    with pytest.raises(wx.workspace.QueryError):
        wx.weixin_agent.instruction_text(wx.weixin_agent.Tool(name=name, instruction=part), text, True)


def test_brain_focus_staged_reference_does_not_need_a_trigger_word(preview, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    send("stage", "", images=[sample_image(), sample_image()])
    tool_reply(model, "effect", referenceParts=["门框", "门扇"])
    reply = send("parts", "前者取门框，后者用在门扇").json()["reply"]
    assert "1.门框" in reply and "2.门扇" in reply and "确认" in reply, reply
    assert not render.called


def test_brain_caption_routes_by_intent_and_uses_only_new_files(preview, setup, monkeypatch):
    send, render, side, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    send("older", "", images=[sample_image()])
    model.reset_mock()
    target = {"customer": "林虹"}
    model.side_effect = [
        decision(inspect=[{"kind": "order", "keys": ["dh"], "target": target}]),
        decision(tool={"name": "front", "target": target, "referenceParts": ["门框", "玻璃"]}),
    ]
    reply = send("caption", "给林虹，第一张用在四周，后一张放中间",
                 images=[sample_image(), sample_image()]).json()["reply"]
    assert "台州林虹" in reply and "1.门框" in reply and "2.玻璃" in reply and "确认" in reply, reply
    assert dialogue_context(model)["agent"]["uploads"] == 2
    assert dialogue_context(model)["agent"]["observations"][0]["values"] == {"dh": "2980"}
    payload = str([call.kwargs["json"] for call in model.await_args_list])
    assert "base64" not in payload and "杭州张老板" not in payload
    assert not render.called
    assert send("accept-caption", "确认").content == b"composite"
    assert side.call_args.args[0]["dhdw"] == "台州林虹"
    assert len(render.call_args.args[0].all_references) == 2


def test_brain_caption_stages_unclear_upload_then_accepts_new_purpose(preview, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "clarify", answer="这张想取哪个部分？")
    reply = send("caption", "这个也看看", images=[sample_image()]).json()["reply"]
    assert "这张想取哪个部分" in reply, reply
    tool_reply(model, "front", referenceParts=["纹理"])
    reply = send("use", "我中意的是表面那种肌理").json()["reply"]
    assert "1.纹理" in reply and "确认" in reply and not render.called, reply
    assert "base64" not in str(model.call_args.kwargs["json"])


def test_brain_caption_can_identify_shared_order_without_current_draft(preview, setup, monkeypatch):
    send, render, _, model = preview
    web_drawing(setup)
    send("clear-active", "新单")
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "front", target={"customer":"林虹"}, referenceParts=["门框"])
    reply = send("first-caption", "林虹的四周想做成这样", images=[sample_image()]).json()["reply"]
    assert "台州林虹" in reply and "1.门框" in reply and "确认" in reply, reply
    assert "base64" not in str(model.call_args.kwargs["json"]) and not render.called


def test_brain_focus_interprets_tone_against_pending_preview(preview, monkeypatch):
    send, render, _, model = preview
    assert "确认" in send("initial-offer", "生成正面效果图订单").json()["reply"]
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "darken")
    reply = send("tone-next", "整体压一档").json()["reply"]
    assert "颜色深一点" in reply and "确认" in reply and not render.called, reply


def test_brain_caption_does_not_drop_an_image_or_invent_approval(preview, quotes, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.side_effect = [decision(tool={"name":"effect", "referenceParts":["门框"]}),
                         decision(tool={"name":"price", "unitPrice":1800})]
    reply = send("bad-caption", "这两个都给我用上", images=[sample_image(), sample_image()]).json()["reply"]
    assert "未执行" in reply and "确认报价" not in reply, reply
    assert not render.called and not quotes.get_all()
    assert model.await_count == 2


def test_brain_caption_only_intake_extractor_receives_the_upload(preview, setup, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.side_effect = [
        decision(tool={"name":"intake"}),
        decision(orderIntent="new", fields={"dhdw":{"value":"温州刘工","quote":"温州刘工"},
                                            "dw":{"value":1890,"quote":"宽1890"}}),
    ]
    reply = send("photo-order", "温州刘工那份开出来，宽1890，其他看附件", images=[sample_image()]).json()["reply"]
    assert "已另开" in reply and "温州刘工" in reply, reply
    planner, extractor = [str(call.kwargs["json"]) for call in model.await_args_list]
    assert "base64" not in planner and "base64" in extractor and not render.called


def test_brain_focus_negative_question_is_not_cancellation(preview, quotes, monkeypatch):
    send, render, _, model = preview
    assert "确认报价" in send("pending-quote", "单价1500").json()["reply"]
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    tool_reply(model, "chat", answer="可以先保留试算，等客户确定再决定。")
    assert "保留试算" in send("consult", "暂不报价呢？").json()["reply"]
    with wx.db() as con:
        assert con.execute("SELECT 1 FROM quote_offers WHERE quote_id IS NULL").fetchone()
    assert "取消" in send("cancel-proposal", "取消报价").json()["reply"]
    model.assert_awaited_once()
    assert not quotes.get_all() and not render.called


@pytest.mark.parametrize("text,part,price", [
    ("改成1,500/平", "500/平", 500), ("每平1，500", "每平1", 1), ("- 1200元/平", "1200元/平", 1200),
])
def test_brain_focus_evidence_cannot_crop_amount(text, part, price):
    assert not pricing.trial_rate(text, part, price)


def test_brain_turn_memory_is_bounded_private_and_clearable(preview, setup, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    tool_reply(model, "chat", answer="门板用乱纹铜，五金保持原样。")
    for n in range(6):
        assert "乱纹铜" in send(f"m{n}", f"第{n}版怎么配？").json()["reply"]
    context = dialogue_context(model)
    turns = dialogue_turns(model)
    assert len(turns) == 8 and "第1版" in turns[0]["content"] and "五金" in turns[-1]["content"]
    assert "turns" not in context["agent"] and "history" not in context and "base64" not in str(context)
    assert model.await_count == 6
    bind_colleague(setup, monkeypatch)
    send("ask-b", "接着说", peer="b")
    assert dialogue_turns(model) == [] and "杭州" not in str(dialogue_context(model))
    send("read", "AI：哪部分要改？")
    assert len(model.call_args.kwargs["json"]["messages"]) == 2
    send("second-read", "AI：继续呢？")
    messages = model.call_args.kwargs["json"]["messages"]
    assert len(messages) == 4 and "哪部分" in messages[1]["content"] and "杭州" not in str(messages)
    assert "清空" in send("forget", "清空对话记忆").json()["reply"]
    send("next", "你还记得吗？")
    assert not dialogue_turns(model)
    render.assert_not_called()


@pytest.mark.parametrize("text,proposal", [
    ("颜色改为3号色 重新生成效果图订单", {"tool": {"name": "render", "layout": "front", "appearance": {"ys": "3号色"}}}),
    ("颜色改为3号色", {"orderIntent": "update", "fields": {"ys": {"quote": "3号色", "value": "3号色"}}}),
    ("林虹 重新生成效果图颜色为3号色", {"tool": {"name": "render", "target": {"customer":"台州林虹"},
                                            "appearance": {"ys": "3号色"}}}),
    ("再看一版3号色，质感收敛些", {"drawing": "front", "fields": {"ys": {"quote":"3号色", "value":"3号色"}}}),
])
def test_brain_render_variants_are_bound_to_original_and_delivered(preview, setup, tmp_path, monkeypatch, text, proposal):
    import main
    send, render, line, model = preview
    app = setup[0].app.state
    task = web_drawing(setup)
    before = main.task_db.get_task(task["id"])
    material(tmp_path, "颜色", "2号色")
    swatch = material(tmp_path, "颜色", "3号色")
    send("open", "查一下台州林虹的订单")
    send("first-image", "生成正面效果图订单")
    assert send("yes", "确认").content == b"composite"
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.return_value = decision(**proposal)
    reply = send("next", text).json()["reply"]
    assert "台州林虹" in reply and "正面效果图订单" in reply and "不修改 ERP 原单" in reply, reply
    assert "颜色「3号色」" in reply and "颜色「2号色」" not in reply and "确认" in reply, reply
    assert dialogue_context(model)["agent"]["orderAccess"] == "shared"
    assert render.call_count == 1
    ticket = send("ok", "确认", auto_delivery=True).json()["delivery"]
    assert send("poll", "", delivery=ticket).content == b"composite"
    assert render.call_count == 2 and line.call_args.args[0]["ys"] == "3号色"
    request = render.call_args.args[0]
    assert request.assets[0]["assetId"] == swatch["id"] and text in request.prompt
    assert app.render_weixin_order.call_args.args[0]["ys"] == "3号色"
    assert send("view", "查看效果图").content == b"composite"
    assert "2号色" in send("read", "查看草稿").json()["reply"]
    assert main.task_db.get_task(task["id"]) == before


def test_brain_multiline_consultation_stays_read_only(preview, setup, quotes, monkeypatch):
    import main
    send, render, side, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    before = main.task_db.load_all_tasks()
    lines = ["型材决定门框截面。", "表面处理影响外观。"]
    plain = "\n".join(lines)
    chat = json.dumps({"tool":{"name":"chat","answer":plain}}, ensure_ascii=False)
    model.side_effect = [
        decision(tool={"name":"chat","answer":lines}),
        {"choices":[{"message":{"content":"\ufeff\x60\x60\x60JSON\n" + chat.replace("\\n", "\n") + "\n\x60\x60\x60"}}]},
        decision(tool={"name":"chat", "answer":["已", "保存报价单"]}),
        decision(tool={"name":"chat", "answer":"没有执行保存操作。"}),
    ]
    assert send("discuss-frame", "不操作，介绍一下边框工艺").json()["reply"] == plain
    assert send("more", "那主要看哪两点呢？").json()["reply"] == plain
    assert any(m["content"] == plain for m in dialogue_turns(model))
    assert send("saved", "报价保存了吗").json()["reply"] == "没有执行保存操作。"
    assert model.await_count == 4
    assert main.task_db.load_all_tasks() == before and not quotes.get_all()
    assert not render.called and not side.called


@pytest.mark.parametrize("content", [
    '{"tool":{"name":"price","target":{"customer":"测试\n甲"},"unitPrice":1500}}',
    '{"tool":{"name":"chat","answer":"一\n二"},"steps":[]}',
    '{"tool":{"name":"chat","answer":"一\n二","unitPrice":1500}}',
    '{"tool":{"name":"chat","answer":["一",{"name":"revise"}]}}',
    '{"tool":{"name":"chat","answer":"一\n二"}}{"tool":{"name":"revise"}}',
    '{"tool":{"name":"chat","answer":"一"},"tool":{"name":"revise"}}',
    '{"tool":{"name":"chat","answer":"一\x00二"}}',
    '说明：{"tool":{"name":"revise"}}',
])
def test_brain_never_recovers_business_actions_from_broken_chat(content):
    with pytest.raises(door_intake.InvalidDecision):
        wx.brain.review_decision(content, "介绍下边框")


def test_doctor_discussion_format_diagnostics(preview, monkeypatch, capsys):
    import asyncio
    import weixin_doctor
    import weixin_evaluation
    _, render, side, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.side_effect = [
        {"choices":[{"message":{"content":"不应输出的私有内容"}}]},
        {"choices":[{"finish_reason":"length","message":{"content":'{"tool":{"name":"chat","answer":"不完整"}}'}}]},
        decision(tool={"name":"chat","answer":["先看截面。","再看表面。"]}),
    ]
    assert not asyncio.run(weixin_evaluation.evaluate(weixin_doctor.simulate, 0, None, selected=[185], repair=True))
    output = capsys.readouterr().out
    assert "对话响应不是 JSON" in output and "长度上限" in output
    assert "私有内容" not in output + str(model.call_args_list) and "开单 JSON" not in output
    assert asyncio.run(weixin_evaluation.evaluate(weixin_doctor.simulate, 0, None, selected=[185], repair=True))
    assert "首答通过 1/1" in capsys.readouterr().out and model.await_count == 3
    assert not render.called and not side.called


def test_brain_replans_after_bad_schema_and_uses_original_brief(preview, setup, monkeypatch):
    send, render, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    text = "林虹那一樘试试乌金，里面的浮雕像揉进门板一样，不要太抢眼"
    model.side_effect = [
        {"choices": [{"message": {"content": "bad-json"}}]},
        decision(tool={"name": "render", "target": {"customer": "林虹"}, "appearance": {"ys": "乌金"}}),
    ]
    reply = send("plan", text).json()["reply"]
    assert model.await_count == 2 and "error" in dialogue_context(model)["agent"]["observations"][0]
    assert "台州林虹" in reply and text in reply and "确认" in reply, reply
    render.assert_not_called()
    send("ok", "确认")
    assert text in render.call_args.args[0].prompt


def test_brain_cannot_invent_or_splice_material_codes(preview, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.return_value = decision(tool={"name": "render", "appearance": {"ys": "5号色"}})
    reply = send("bad", "给这张图换2.5号色").json()["reply"]
    assert model.await_count == 2 and "未改订单" in reply and "确认" not in reply, reply
    send("ok", "确认")
    render.assert_not_called()


def test_brain_corrects_missing_target_and_keeps_customers_separate(preview, setup, monkeypatch):
    send, render, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.side_effect = [
        decision(tool={"name":"render", "appearance":{"ys":"浅灰"}}),
        decision(tool={"name":"render", "target":{"customer":"林虹"}, "appearance":{"ys":"浅灰"}}),
    ]
    reply = send("other", "林虹那扇试一下浅灰").json()["reply"]
    assert "台州林虹" in reply and "浅灰" in reply and model.await_count == 2, reply
    context = dialogue_context(model)
    assert "杭州" not in str(context) and not dialogue_turns(model) and not context.get("recent")
    assert "target.customer" in context["agent"]["observations"][-1]["error"]
    render.assert_not_called()


def test_brain_does_not_override_clarification_with_a_keyword_edit(preview, monkeypatch):
    send, render, _, model = preview
    send("start", "生成正面效果图订单")
    assert send("confirm", "确认").content == b"composite"
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    question = "你指的是中间的竖线还是四周的边线？"
    tool_reply(model, "clarify", answer=question)
    assert question in send("ask", "门扇的线条太粗了 改细一点").json()["reply"]
    send("nothing", "确认")
    assert render.call_count == 1


def test_brain_read_must_identify_other_customer_before_access(preview, setup, monkeypatch):
    send, render, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.side_effect = [
        decision(inspect=[{"kind":"order", "keys":["dhdw"]}]),
        decision(inspect=[{"kind":"order", "target":{"customer":"林虹"}, "keys":["dhdw"]}]),
        decision(tool={"name":"render", "target":{"customer":"林虹"}, "appearance":{"ys":"浅灰"}}),
    ]
    reply = send("other", "林虹那扇试一下浅灰").json()["reply"]
    assert "台州林虹" in reply and "杭州" not in reply and model.await_count == 3
    context = dialogue_context(model)
    assert "杭州" not in str(context)
    error, record = context["agent"]["observations"]
    assert "target.customer" in error["error"] and record["values"]["dhdw"] == "台州林虹"
    render.assert_not_called()


@pytest.mark.parametrize(("value", "price"), [
    ("一千四百八一平", 1480), ("1480每平方", 1480), ("1480", 1480), ("1480/平", 1480),
    ("一千四百八十元每平方米", 1480), ("一千九百元一平", 1900),
])
def test_waiting_rate_answers_only_the_bound_question(preview, setup, quotes, monkeypatch, value, price):
    send, render, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "quote_image", target={"customer":"林虹"})
    question = send("order", "林虹的报价单").json()["reply"]
    assert "台州林虹" in question and "门体每平方米" in question
    model.reset_mock()
    model.side_effect = TimeoutError()
    reply = send("answer", value).json()["reply"]
    assert "台州林虹" in reply and f"{price} 元/㎡" in reply and "待确认" in reply, reply
    assert send("answer", value).json()["reply"] == reply
    model.assert_not_awaited()
    assert not quotes.get_all() and not render.called


@pytest.mark.parametrize("interruption, value", [
    (None, "1300单价"),
    (None, "1300/平方"),
    ("invalid", "1300/平方"),
    ("timeout", "每平1300"),
])
def test_shared_quote_after_numbered_order_keeps_pending_price(
        preview, setup, quotes, monkeypatch, interruption, value):
    import main
    send, render, _, model = preview
    task = web_drawing(setup, "杭州周工", 1430)
    main.task_db.update_task(task["id"], {"params": {**task["params"], "dh":2600}})
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "quote_image", target={"customer":"杭州周工"})
    question = send("by-id", f"#{task['id']} 杭州周工 报价单发一下").json()["reply"]
    assert "杭州周工" in question and "1430 × 2600" in question and "每平方米" in question, question
    if interruption:
        if interruption == "timeout":
            model.side_effect = TimeoutError()
        else:
            model.return_value = decision(tool={"name":"not_registered"})
        failure = send("unclear", "我再说一遍哈").json()["reply"]
        assert "待确认" not in failure and not quotes.get_all()
    model.reset_mock()
    model.side_effect = AssertionError("a known answer to the bound price question must not need the model")
    reply = send("new-rate", value).json()["reply"]
    assert "杭州周工" in reply and "1300 元/㎡" in reply and "待确认" in reply, reply
    assert "杭州张老板" not in reply and not quotes.get_all()
    assert send("new-rate", value).json()["reply"] == reply
    assert send("confirm-rate", "确认报价").content == b"quote-jpeg"
    assert quotes.get_by_id(1)["doorGroups"][0]["taskId"] == task["id"]
    model.assert_not_awaited()
    render.assert_not_called()


def test_repeated_explicit_price_and_request_reuse_pending_preview(preview, setup, quotes, monkeypatch):
    send, _, _, model = preview
    task = web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "quote_image", target={"customer":"林虹"})
    question = send("select", f"#{task['id']} 台州林虹 报价单发一下").json()["reply"]
    assert question.count("台州林虹") == 1 and "每平方米" in question
    with wx.db() as con:
        # Simulate a dropped prompt on a server upgraded during a conversation.
        con.execute("DELETE FROM agent_slots")
    model.reset_mock()
    trial = send("rate", "1300单价").json()["reply"]
    assert "1300 元/㎡" in trial and "待确认" in trial
    with wx.db() as con:
        before = tuple(con.execute("SELECT request_key,expires FROM quote_offers").fetchone())
    assert send("repeat", "1300/平方").json()["reply"] == trial
    model.assert_not_awaited()
    tool_reply(model, "price")
    assert send("prepare", "生成报价单").json()["reply"] == trial
    with wx.db() as con:
        assert tuple(con.execute("SELECT request_key,expires FROM quote_offers").fetchone()) == before
    assert not quotes.get_all()
    assert send("confirm", "确认报价").content == b"quote-jpeg"
    assert len(quotes.get_all()) == 1


def test_pending_preview_does_not_mask_a_different_spoken_price(preview, setup, quotes, monkeypatch):
    send, _, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "quote_image", target={"customer":"林虹"})
    assert "每平方米" in send("select", "林虹的报价单").json()["reply"]
    first = send("initial-price", "1300单价").json()["reply"]
    assert "台州林虹" in first and "1300 元/㎡" in first
    model.reset_mock()
    updated = send("update", "每平一千四百八十").json()["reply"]
    assert "台州林虹" in updated and "1480 元/㎡" in updated and "1300 元/㎡" not in updated
    model.assert_not_awaited()
    # The model missed the new amount. Never present the old price as the new calculation.
    tool_reply(model, "price")
    reply = send("unresolved", "重新报价，门体预算一千五百左右").json()["reply"]
    assert "1480 元/㎡" not in reply and "待确认" not in reply
    assert not quotes.get_all()


@pytest.mark.parametrize("reset", ["delete", "replace", "switch", "clear", "expire", "cancel"])
def test_interrupted_price_recovery_does_not_revive_invalid_work(preview, setup, quotes, monkeypatch, reset):
    import main
    send, _, _, model = preview
    task = web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "quote_image", target={"customer":"林虹"})
    assert "每平方米" in send("ask", "林虹的报价单呢").json()["reply"]
    if reset == "delete":
        main.delete_task(task["id"], setup[1])
    elif reset == "replace":
        main.task_db.update_task(task["id"], {"params": {**task["params"], "dw":2000}})
    elif reset == "switch":
        tool_reply(model, "open", target={"customer":"杭州张老板"})
        send("switch", "看看杭州张老板的单子")
    elif reset == "expire":
        with wx.db() as con:
            con.execute("UPDATE agent_slots SET expires=0")
            con.execute("UPDATE agent_work SET updated=updated-3700")
    else:
        send("reset", "清空对话记忆" if reset == "clear" else "取消")
    model.reset_mock()
    tool_reply(model, "clarify", answer="想给哪单报价？")
    assert "待确认" not in send("rate", "1300/平方").json()["reply"]
    model.assert_awaited_once()
    assert not quotes.get_all()


@pytest.mark.parametrize(("message", "tool", "quoted"), [
    ("颜色深一点", {"name":"darken"}, False),
    ("颜色深一点", {"name":"edit","target":{"customer":"台州林虹","door":"对开门"}}, True),
    ("调整林虹的效果图 颜色深一点!", {"name":"edit","target":{"customer":"台州林虹","door":"对开门"}}, False),
    ("再压一压明度，五金维持原样", {"name":"darken","target":{"customer":"林虹"}}, False),
])
def test_delivered_render_keeps_the_active_subject(preview, setup, monkeypatch, message, tool, quoted):
    import main
    send, render, line, model = preview
    task = web_drawing(setup)
    before = main.task_db.get_task(task["id"])
    send("open", "查一下台州林虹的订单")
    assert "确认" in send("prepare-first", "生成正面效果图订单").json()["reply"]
    ticket = send("approve", "确认", auto_delivery=True).json()["delivery"]
    assert send("poll", "", delivery=ticket).content == b"composite"
    with wx.db() as con:
        con.execute("UPDATE effects SET started=started-3420")
        con.execute("UPDATE agent_turns SET created=created-3420")
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.return_value = decision(tool=tool)
    reply = send("revise", message, quoted=quoted).json()["reply"]
    assert dialogue_context(model)["agent"]["quoted"] is quoted
    assert "台州林虹" in reply and "修改正面效果图" in reply and "确认" in reply, reply
    assert render.call_count == 1
    assert send("ok", "确认").content == b"composite"
    req = render.call_args.args[0]
    assert req.style_reference["role"] == "previous" and message in req.prompt
    assert line.call_count == 1 and render.call_count == 2
    assert main.task_db.get_task(task["id"]) == before


def test_current_order_echo_is_not_a_new_customer_search(preview, setup, monkeypatch, quotes):
    send, _, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "quote_image", target={"customer":"林虹"})
    assert "门体每平方米" in send("order", "林虹的报价单").json()["reply"]
    subject = {"customer":"台州林虹", "door":"对开门"}
    model.side_effect = [
        decision(inspect=[{"kind":"order", "target":subject, "keys":["dw"]}]),
        decision(tool={"name":"price", "target":subject, "unitPrice":1480}),
    ]
    reply = send("complex", "就按照每平1480帮我核一遍").json()["reply"]
    assert "台州林虹" in reply and "1480 元/㎡" in reply, reply
    assert dialogue_context(model)["agent"]["awaiting"] == "unitPrice"
    assert dialogue_context(model)["agent"]["observations"][-1]["values"]["dw"] == "1800"
    assert not quotes.get_all()


def test_agent_only_loads_field_rules_for_intake_and_never_reuses_other_fields(preview, setup, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.side_effect = [
        decision(tool={"name":"intake"}),
        decision(orderIntent="new", fields={"dhdw":{"value":"温州刘工","quote":"温州刘工"},
                                            "dw":{"value":1890,"quote":"宽1890"}}),
    ]
    reply = send("entry", "另外温州刘工还有一樘，宽1890").json()["reply"]
    assert "已另开" in reply and "温州刘工" in reply
    planner, intake = [c.kwargs["json"]["messages"][0]["content"] for c in model.await_args_list]
    assert "开单员" not in planner and "字段字典" not in planner and "quote_edit" in planner
    assert "字段字典" in intake and "quote_edit" not in intake
    item = setup[0].get(PATH + "/drafts").json()["items"][0]
    fields = setup[0].get(PATH + "/drafts/" + item["id"]).json()["fields"]
    assert {f["key"] for f in fields} == {"dhdw", "dw"}
    render.assert_not_called()


def test_rate_after_a_design_question_and_ignored_model_price(preview, setup, monkeypatch, quotes):
    send, _, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "price", target={"customer":"林虹"})
    assert "门体每平方米" in send("quote", "林虹先算下价").json()["reply"]
    tool_reply(model, "chat", answer="拉丝的方向感会更明显。")
    send("side", "拉丝和乱纹的区别呢")
    assert dialogue_context(model)["agent"]["awaiting"] == "unitPrice"
    assert "1480 元/㎡" in send("answer", "1480").json()["reply"]
    tool_reply(model, "price", unitPrice=3000)
    assert "待确认" not in send("dimension", "门框高度3000").json()["reply"]
    assert not quotes.get_all()


@pytest.mark.parametrize("reset", ["delete", "replace", "switch", "clear", "expire", "cancel"])
def test_rate_slot_cannot_cross_order_or_outlive_question(preview, setup, quotes, monkeypatch, reset):
    import main
    send, _, _, model = preview
    task = web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "price", target={"customer":"林虹"})
    assert "门体每平方米" in send("ask", "林虹先算个价").json()["reply"]
    if reset == "delete":
        main.delete_task(task["id"], setup[1])
    elif reset == "replace":
        main.task_db.update_task(task["id"], {"params": {**task["params"],"dw":2000}})
    elif reset == "switch":
        tool_reply(model, "open", target={"customer":"杭州张老板"})
        send("switch", "看看杭州张老板的单子")
    elif reset == "expire":
        with wx.db() as con:
            con.execute("UPDATE agent_slots SET expires=0")
    else:
        send("reset", "清空对话记忆" if reset == "clear" else "取消")
    tool_reply(model, "clarify", answer="你想调整什么参数？")
    assert "待确认" not in send("rate", "1480").json()["reply"]
    assert not dialogue_context(model)["agent"]["awaiting"] and not quotes.get_all()


@pytest.mark.parametrize("value", ["负一千", "0", "一千或两千", "宽1480", "1800*2400", "每套1480", "1 480", "2.5号色", "1400到1500"])
def test_rate_answer_rejects_non_rates(value):
    assert pricing.rate_answer(value) is None


def test_rate_answer_keeps_final_digit():
    assert pricing.rate_answer("一四八一平") == 1481
    assert pricing.rate_answer("一千四百八十一元每平") == 1481


def test_price_before_unit_or_after_unit_and_negative_scope(preview, quotes, monkeypatch):
    assert pricing.rate_answer("一平方米按两千三") == 2300
    assert pricing.rate_answer("一平1500到1600") is None
    assert pricing.rate_answer("一平1500，另一平1600") is None
    assert pricing.rate_answer("一平板门1500") is None
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.side_effect = [decision(tool={"name": "price", "unitPrice": 1500}),
                         decision(tool={"name": "price", "unitPrice": 1500,
                                        "instruction": "门体一平一千五", "evidence": "一平一千五"})]
    reply = send("trial", "先别出图，门体一平一千五，别保存。").json()["reply"]
    assert "1500 元" in reply and "确认报价" in reply
    assert not quotes.get_all() and not render.called


def test_brain_switch_and_revise_only_the_resolved_image(preview, monkeypatch):
    send, render, line, model = preview
    send("start", "生成正面效果图订单")
    assert send("ok", "确认").content == b"composite"
    first = render.call_args.args[0]
    add_single_door(send, model)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "edit", target={"customer":"张老板"})
    reply = send("switch", "张老板的效果图，竖纹要细腻些").json()["reply"]
    assert "杭州张老板" in reply and "修改正面效果图" in reply, reply
    model.side_effect = [decision(tool={"name":"edit", "prompt":"不能使用模型自行添加的内容"}),
                         decision(tool={"name":"edit"})]
    reply = send("more", "再把把手上移一点").json()["reply"]
    assert "竖纹要细腻些" in reply and "把手上移" in reply and "确认" in reply, reply
    assert "竖纹要细腻些" in dialogue_context(model)["render"]["pendingEdit"]
    assert render.call_count == 1
    assert send("save", "确认").content == b"composite"
    request = render.call_args.args[0]
    assert "模型自行" not in request.prompt and "竖纹要细腻些" in request.prompt and "把手上移" in request.prompt
    assert line.call_count == 1 and request.line_art == first.line_art
    model.side_effect = None
    tool_reply(model, "edit", target={"customer":"王老板"})
    assert "没有可修改" in send("not-here", "王老板的效果图也这样调整").json()["reply"]
    assert render.call_count == 2


def test_brain_batch_quote_and_existing_image_have_distinct_subjects(preview, quotes, monkeypatch):
    send, render, line, model = preview
    send("start", "生成正面效果图订单")
    assert send("ok", "确认").content == b"composite"
    add_single_door(send, model)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    left, right = "王老板按1500每平报价", "张老板的效果图去掉反光"
    model.return_value = decision(steps=[
        {"text":left, "tool":{"name":"price","unitPrice":1500,"target":{"customer":"王老板"}}},
        {"text":right, "tool":{"name":"edit","target":{"customer":"张老板"}}},
    ])
    reply = send("both", left + "，" + right).json()["reply"]
    assert "确认报价" in reply and "修改正面效果图" in reply and "确认生成效果图" in reply, reply
    assert render.call_count == 1 and not quotes.get_all()
    assert send("approved", re.search("确认生成效果图 [0-9]{6}", reply)[0]).content == b"composite"
    request = render.call_args.args[0]
    assert right in request.prompt and "王老板" not in request.prompt
    assert line.call_count == 1 and not quotes.get_all()


def test_brain_replans_after_unsupported_target_without_exposing_other_data(preview, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.side_effect = [decision(tool={"name":"open","target":{"customer":"虚构客户"}}),
                         decision(tool={"name":"open"})]
    reply = send("current", "我这樘什么情况？").json()["reply"]
    assert "杭州张老板" in reply and "虚构客户" not in reply, reply
    assert "target" in dialogue_context(model)["agent"]["observations"][-1]["error"]
    render.assert_not_called()


def test_brain_followup_revises_pending_appearance_without_writing(preview, setup, monkeypatch):
    import main
    send, render, side, model = preview
    before = main.task_db.load_all_tasks()
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "render", layout="front", appearance={"ys":"3号色", "zmls":"长拉手"})
    assert "3号色" in send("one", "先看3号色搭长拉手，做成正面的订单").json()["reply"]
    tool_reply(model, "render", appearance={"ys":"2.5号色"})
    reply = send("two", "想想还是2.5号色，别的照旧").json()["reply"]
    assert "长拉手" in reply and "2.5号色" in reply and "正面效果图订单" in reply
    assert dialogue_context(model)["render"]["pendingAppearance"] == {"ys":"3号色", "zmls":"长拉手"}
    render.assert_not_called()
    assert send("yes", "确认").content == b"composite"
    assert side.call_args.args[0]["ys"] == "2.5号色" and side.call_args.args[0]["zmls"] == "长拉手"
    assert main.task_db.load_all_tasks() == before


def test_brain_failed_replan_cannot_confirm_old_image(preview, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "render", appearance={"ys":"灰色"})
    assert "确认" in send("pending", "来个灰色方案").json()["reply"]
    model.side_effect = TimeoutError()
    assert "超时" in send("failed", "还是换紫铜").json()["reply"]
    send("approve", "确认")
    render.assert_not_called()


def test_brain_outage_distinguishes_service_error_from_invalid_plan(preview, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.side_effect = HTTPException(502, "模型服务返回 401：test-token-must-not-leak")
    reply = send("issue", "照着上次想法再试一张").json()["reply"]
    assert model.await_count == 1 and "鉴权" in reply and "401" in reply and "test-token" not in reply, reply
    assert "最近订单" not in reply
    model.side_effect = [TimeoutError(), decision(tool={"name":"render", "appearance":{"ys":"银灰"}})]
    reply = send("retry", "试试银灰").json()["reply"]
    assert model.await_count == 3 and "银灰" in reply and "确认" in reply
    render.assert_not_called()


def test_brain_named_variant_does_not_reuse_other_customer_or_approval(preview, setup, monkeypatch):
    send, render, _, model = preview
    web_drawing(setup)
    web_drawing(setup, "宁波林虹", 1900)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.return_value = decision(tool={"name":"render", "target":{"customer":"台州林虹"}, "appearance":{"ys":"乌金"}})
    reply = send("ambiguous", "林虹来个乌金版").json()["reply"]
    assert "台州林虹" in reply and "宁波林虹" in reply and "确认" not in reply, reply
    assert "确认" in send("unique", "台州林虹来个乌金版").json()["reply"]
    assert "取消" in send("cancel", "取消").json()["reply"]
    send("stale", "确认")
    render.assert_not_called()


def test_weixin_doctor_is_synthetic_and_never_runs_tools(preview, monkeypatch, capsys):
    import asyncio
    import weixin_doctor
    _, render, line, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    assert weixin_doctor.local_checks()
    model.assert_not_awaited()
    tool_reply(model, "render", layout="front", appearance={"ys":"7号色","zmls":"长拉手"})
    assert asyncio.run(weixin_doctor.probe())
    assert "杭州" not in str(dialogue_context(model))
    model.side_effect = wx.HTTPException(502, "模型服务返回 429：private-provider-detail")
    assert not asyncio.run(weixin_doctor.probe())
    output = capsys.readouterr().out
    assert "429" in output and "private-provider-detail" not in output
    model.reset_mock()
    model.side_effect = [
        decision(tool={"name":"edit"}),
        decision(tool={"name":"chat","answer":"哑光更耐看。"}),
        decision(steps=[
            {"text":"给测试甲每平1650报价", "tool":{"name":"price","target":{"customer":"测试甲"},"unitPrice":1650}},
            {"text":"测试乙出线稿", "tool":{"name":"sheet","target":{"customer":"测试乙"}}},
        ]),
    ]
    assert asyncio.run(weixin_doctor.scenarios())
    assert model.await_count == 3 and "杭州" not in str(model.call_args_list)
    assert "门体每平方米" in str(model.call_args_list[1].kwargs["json"]["messages"][2])
    render.assert_not_called()
    line.assert_not_called()


def test_extended_scenarios_validate_final_rows_without_real_orders(preview, monkeypatch):
    import asyncio
    import weixin_doctor
    _, render, line, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.side_effect = [
        decision(tool={"name":"edit"}),
        decision(tool={"name":"chat", "answer":"哑光更耐看。"}),
        decision(steps=[
            {"text":"给测试甲每平1650报价", "tool":{"name":"price","target":{"customer":"测试甲"},"unitPrice":1650}},
            {"text":"测试乙出线稿", "tool":{"name":"sheet","target":{"customer":"测试乙"}}},
        ]),
        decision(tool={"name":"price","unitPrice":1480}),
        decision(tool={"name":"chat","answer":"窄边通常显高。"}),
        decision(tool={"name":"quote_edit","edits":[{"op":"add","label":"防撞条","price":300,"unit":"套"}]}),
        decision(tool={"name":"quote_edit","edits":[{"op":"remove","target":"隔音条"},
                                                    {"op":"set","target":"上楼","price":100}]}),
        decision(tool={"name":"quote_edit","edits":[{"op":"set","target":"最后那个","row":3,"quantity":2}]}),
        decision(tool={"name":"clarify","about":"quote_edit","answer":"吊装费是多少？"}),
    ]
    assert asyncio.run(weixin_doctor.scenarios(extended=True))
    assert model.await_count == 9 and "杭州" not in str(model.call_args_list)
    render.assert_not_called()
    line.assert_not_called()


def test_brain_model_reads_then_decides_without_sending_directory(preview, setup, quotes, monkeypatch):
    send, render, _, model = preview
    web_drawing(setup)
    web_drawing(setup, "无关客户甲")
    monkeypatch.setattr(effect.render_db, "list_assets", Mock(return_value=[
        {"name": "乱纹铜", "category": "纹理", "src": "private-path", "remark": "secret"}]))
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    target = {"customer": "台州林虹"}
    model.reset_mock()
    model.side_effect = [
        decision(inspect=[{"kind": "order", "keys": ["dh"], "target": target}, {"kind": "assets", "q": "乱纹"}]),
        decision(tool={"name": "lookup", "target": target}, lookup=["dh"]),
    ]
    text = "台州林虹那扇要做乱纹，先告诉我它有多高？"
    reply = send("lookup", text).json()["reply"]
    assert "2980" in reply and "台州林虹" in reply
    context = dialogue_context(model)
    info = context["agent"]["observations"]
    assert info[0]["values"] == {"dh": "2980"} and info[1]["matches"] == [["乱纹铜", "纹理"]]
    assert not any(k in str(context) for k in ("无关客户甲", "私人备注", "raw-only", "private-path", "secret"))
    assert send("lookup", text).json()["reply"] == reply and model.await_count == 2
    assert not quotes.get_all()
    render.assert_not_called()


def batch_response():
    return decision(steps=[
        {"text": "给台州林虹每平1500报价", "tool": {"name": "price", "unitPrice": 1500, "target": {"customer": "台州林虹"}}},
        {"text": "再给钱国军出效果图", "tool": {"name": "effect", "target": {"customer": "钱国军"}}},
        {"text": "杭州张老板要线稿", "tool": {"name": "sheet", "target": {"customer": "杭州张老板"}}},
    ])


BATCH_TEXT = "给台州林虹每平1500报价，再给钱国军出效果图，杭州张老板要线稿"


def test_brain_batch_independent_confirmations_reversed_and_retries(preview, setup, quotes, monkeypatch):
    send, render, side, model = preview
    pricing_task = web_drawing(setup)
    web_drawing(setup, "钱国军", 2200)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.return_value = batch_response()
    reply = send("plan", BATCH_TEXT).json()["reply"]
    assert "8046 元" in reply and "2200" in reply and "线稿" in reply, reply
    price, art, sheet = re.findall(r"「([^」]+ \d{6})」", reply)
    assert send("plan", BATCH_TEXT).json()["reply"] == reply
    assert "分别" in send("bare", "确认").json()["reply"]
    assert "单独发送" in send("quoted", art, quoted=True).json()["reply"]
    assert not quotes.get_all() and not render.called
    assert send("art", art).content.startswith(b"\xff\xd8")
    assert side.call_args.args[0]["dhdw"] == "钱国军"
    send("art", art)
    assert "失效" in send("art-again", art).json()["reply"]
    render.assert_called_once()
    assert send("save", price).headers["x-door-quote"] == "1"
    assert quotes.get_by_id(1)["doorGroups"][0]["taskId"] == pricing_task["id"]
    assert send("sheet", sheet).content == b"jpg"
    assert setup[0].app.state.render_weixin_sheet.call_args.args[0]["dhdw"] == "杭州张老板"
    assert "杭州张老板" in send("original", "查看草稿").json()["reply"]
    model.assert_awaited_once()


def test_brain_batch_never_crosses_binding_or_deleted_order(preview, setup, quotes, monkeypatch):
    import main
    send, render, _, model = preview
    web_drawing(setup)
    art_task = web_drawing(setup, "钱国军", 2200)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.return_value = batch_response()
    reply = send("batch", BATCH_TEXT).json()["reply"]
    price, art, _ = re.findall(r"「([^」]+ \d{6})」", reply)
    main.delete_task(art_task["id"], setup[1])
    assert "失效" in send("stale", art).json()["reply"]
    bind_colleague(setup, monkeypatch)
    assert "失效" in send("other", price, peer="b").json()["reply"]
    assert "已取消" in send("cancel", "取消批量").json()["reply"]
    assert "失效" in send("after", price).json()["reply"]
    assert not render.called and not quotes.get_all()


def test_brain_batch_missing_price_keeps_target_and_existing_offer(preview, setup, quotes, monkeypatch):
    send, render, _, model = preview
    task = web_drawing(setup)
    web_drawing(setup, "钱国军", 2200)
    assert "4320 元" in send("standalone", "单价1000/平方").json()["reply"]
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.return_value = decision(steps=[
        {"text": "给台州林虹报价", "tool": {"name": "price", "target": {"customer": "台州林虹"}}},
        {"text": "钱国军要效果图", "tool": {"name": "effect", "target": {"customer": "钱国军"}}},
    ])
    reply = send("group", "给台州林虹报价，钱国军要效果图").json()["reply"]
    assert "补单价" in reply and "确认生成效果图" in reply, reply
    preview_b = send("rate-b", "1500元/平").json()["reply"]
    assert "8046 元" in preview_b and "台州林虹" in preview_b, preview_b
    price = re.search("确认报价 [0-9]{6}", preview_b)[0]
    assert "分别" in send("unsafe", "确认报价").json()["reply"] and not quotes.get_all()
    assert send("save-b", price).headers["x-door-quote"] == "1"
    assert quotes.get_by_id(1)["doorGroups"][0]["taskId"] == task["id"]
    assert "已取消" in send("stop", "取消批量").json()["reply"]
    assert send("save-a", "确认报价").headers["x-door-quote"] == "2"
    assert quotes.get_by_id(2)["customerName"] == "杭州张老板"
    model.assert_awaited_once()
    render.assert_not_called()


@pytest.mark.parametrize(("text", "label", "price", "qty"), [
    ("加一项 墙厚超宽 1000/套", "墙厚超宽", 1000, None),
    ("加1项 墙厚超宽 1000/套", "墙厚超宽", 1000, 1),
    ("搬运也放进去吧，一千二一套", "搬运", 1200, None),
    ("玻璃贴膜也算进去，1000一套", "玻璃贴膜", 1000, None),
    ("另外还有一套手工花饰，900块钱", "手工花饰", 900, 1),
    ("还差个 AF-12 备用锁 760/套", "AF-12 备用锁", 760, None),
    ("别漏了上楼服务，2套，单套280", "上楼服务", 280, 2),
])
def test_agent_quote_append_uses_live_rows_not_a_row_command(preview, quotes, monkeypatch, text, label, price, qty):
    send, render, _, model = preview
    send("rate", "单价1500/平方")
    send("items", "新增指纹锁680元/套，新增铝雕滑盖拉手1999元/套")
    assert send("save", "确认报价").headers["x-door-quote"] == "1"
    original = quotes.get_by_id(1)
    assert len(original["doorGroups"][0]["items"]) == 3
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    tool_reply(model, "quote_edit", edits=[{"op":"add","label":label,"price":price,"quantity":qty,"unit":"套"}])
    reply = send("extra", text).json()["reply"]
    assert "04　" + label in reply and f"{qty or 1} 套 × {price} 元/套" in reply, reply
    assert f"新增：04 {label}" in reply
    assert dialogue_context(model)["quote"]["rows"][-1][1] == "铝雕滑盖拉手"
    assert model.await_count == 1 and len(quotes.get_all()) == 1
    assert send("extra", text).json()["reply"] == reply
    assert send("save2", "确认报价").headers["x-door-quote"] == "2"
    rows = quotes.get_by_id(2)["doorGroups"][0]["items"]
    assert len(rows) == 4 and rows[-1]["quantity"] == (qty or 1)
    assert rows[-1]["unitPrice"] == price and quotes.get_by_id(1) == original
    render.assert_not_called()


@pytest.mark.parametrize("text,price,quantity", [
    ("搬运两套", 2, None),
    ("搬运1000一套", 10001, None),
    ("搬运2套，单价300元", 2, 300),
    ("搬运2套，单价300元", 300, 1),
    ("搬运1000或1500", 1500, None),
    ("搬运-300元", 300, None),
])
def test_quote_evidence_rejects_spliced_or_omitted_values(text, price, quantity):
    edit = pricing.Edit(op="add", label="搬运", price=price, quantity=quantity)
    with pytest.raises(pricing.NeedDetail):
        pricing.resolve_edits(pricing.Revision(text, [edit], semantic=True), [])


@pytest.mark.parametrize("amount,expected", [
    ("三百一套", 300), ("一千二百一套", 1200), ("三百零一元", 301), ("三百一十元", 310),
    ("一千二一套", 1200), ("一千一元", 1100), ("三十一元", 31),
])
def test_spoken_rate_classifier_is_not_a_price_digit(amount, expected):
    for price in (expected, expected + 10):
        edit = pricing.Edit(op="add", label="补漆", price=price)
        revision = pricing.Revision("补漆" + amount, [edit], semantic=True)
        if price == expected:
            assert pricing.resolve_edits(revision, []) == [edit]
        else:
            with pytest.raises(pricing.NeedDetail):
                pricing.resolve_edits(revision, [])


@pytest.mark.parametrize("unit", ["趟", "车", "工日", "箱"])
def test_quote_uses_existing_units_for_spoken_quantity(unit):
    rows = [{"productName":"调整项","unit":unit}]
    text = "调整项就按两" + unit
    edit = pricing.Edit(op="set", target="调整项", quantity=2, unit=unit)
    assert pricing.resolve_edits(pricing.Revision(text, [edit], semantic=True), rows) == [edit]
    wrong = pricing.Edit(op="set", target="调整项", price=2)
    with pytest.raises(pricing.NeedDetail):
        pricing.resolve_edits(pricing.Revision(text, [wrong], semantic=True), rows)


def test_agent_quote_repair_sees_the_issue_and_keeps_all_charges(numbered_quote, quotes, monkeypatch):
    send, model = numbered_quote
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    items = [{"op":"add","label":"上楼","price":320}, {"op":"add","label":"保洁","price":50}]
    model.side_effect = [decision(tool={"name":"quote_edit","edits":items[:1]}),
                         decision(tool={"name":"quote_edit","edits":items})]
    reply = send("both", "漏了两项，上楼320，保洁50").json()["reply"]
    assert "05　上楼" in reply and "06　保洁" in reply and "9130 元" in reply, reply
    assert model.await_count == 2 and "error" in dialogue_context(model)["agent"]["observations"][-1]
    assert not quotes.get_all()


def test_agent_quote_repair_cannot_switch_to_a_new_price(numbered_quote, quotes, monkeypatch):
    send, model = numbered_quote
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.side_effect = [decision(tool={"name":"quote_edit","edits":[{"op":"add","label":"运费","price":800}]}),
                         decision(tool={"name":"price","unitPrice":150})]
    reply = send("bad", "还有运费150元").json()["reply"]
    assert "报价合计" not in reply and "没有核对" in reply and "可说" not in reply, reply
    assert "还未核对" in send("no", "确认报价").json()["reply"]
    assert not quotes.get_all()


def test_agent_quote_interprets_description_but_cannot_override_explicit_row(numbered_quote, quotes, monkeypatch):
    send, model = numbered_quote
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "quote_edit", edits=[{"op":"remove","target":"最下面那个","row":4}])
    reply = send("remove", "最下面那个就免了吧").json()["reply"]
    assert "8160 元" in reply and "04　拉手" not in reply, reply
    assert "移除：原 04 拉手（“最下面那个”）" in reply
    tool_reply(model, "quote_edit", edits=[{"op":"set","target":"指纹锁","row":3,"price":300}])
    reply = send("wrong", "指纹锁就300吧").json()["reply"]
    assert "不符" in reply and "报价合计" not in reply, reply
    assert not quotes.get_all()


def test_agent_quote_clarification_carries_item_but_not_price(numbered_quote, quotes, monkeypatch):
    send, model = numbered_quote
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "clarify", about="quote_edit", answer="吊装服务单价是多少？")
    assert "吊装" in send("ask-cost", "刚才忘了，吊装服务也算上").json()["reply"]
    assert "还未核对" in send("premature", "确认报价").json()["reply"]
    tool_reply(model, "quote_edit", edits=[{"op":"add","label":"吊装服务","price":300,"unit":"趟"}])
    reply = send("extra-rate", "300一趟").json()["reply"]
    assert "05　吊装服务" in reply and "300 元/趟" in reply and "9060 元" in reply, reply
    assert dialogue_context(model)["agent"]["awaiting"] == "quoteDetail"
    assert not quotes.get_all()


def test_brain_quote_reads_rows_and_resolves_only_missing_detail(numbered_quote, quotes, monkeypatch):
    send, model = numbered_quote
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.side_effect = [
        decision(inspect=[{"kind": "quote"}]),
        decision(tool={"name": "quote_edit", "edits": [
            {"op": "remove", "target": "04拉手"}, {"op": "set", "target": "06", "price": 1680, "unit": "套"}]}),
    ]
    reply = send("edit", "04拉手去掉 06价格改为1680/套").json()["reply"]
    assert "没有找到 06" in reply and "04 拉手" in reply and "1680 元/套" in reply, reply
    rows = dialogue_context(model)["agent"]["observations"][0]["rows"]
    assert rows[-1][1] == "拉手" and len(rows) == 4
    assert "还未核对" in send("too-soon", "确认报价").json()["reply"]
    assert "8840 元" in send("resolve", "是第3项").json()["reply"]
    assert not quotes.get_all() and model.await_count == 2


def test_brain_staged_images_use_metadata_only_and_need_user_confirmation(preview, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    assert "收到 2 张" in send("images", "", images=[sample_image(), sample_image()]).json()["reply"]
    tool_reply(model, "effect")
    reply = send("design", "成品就按刚才那两张来").json()["reply"]
    assert "2.自动匹配" in reply and "确认" in reply, reply
    assert dialogue_context(model)["render"]["attached"] == 2
    assert "base64" not in str(model.call_args.kwargs["json"])
    assert not render.called
    send("approve", "确认")
    assert len(render.call_args.args[0].all_references) == 2
    model.assert_awaited_once()


def test_brain_explicit_navigation_and_reference_collection_stay_local(preview, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    assert "杭州张老板" in send("tasks", "ERP绘图任务").json()["reply"]
    assert "杭州张老板" in send("drafts", "最近草稿").json()["reply"]
    send("page", "最近订单2")
    reply = send("refs", "参考图：门扇、圆盘、门套").json()["reply"]
    assert "0/3" in reply and "门扇" in reply, reply
    model.assert_not_awaited()
    render.assert_not_called()


def test_brain_switch_and_read_only_after_web_deletion(preview, setup, quotes, monkeypatch):
    import main
    send, render, _, model = preview
    task = web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "chat", answer="这版选竖向拉丝。")
    send("consult", "喜欢细纹")
    tool_reply(model, "price", target={"customer": "台州林虹"}, unitPrice=1500)
    assert "8046 元" in send("change", "给台州林虹报价每平1500").json()["reply"]
    assert "细纹" not in str(dialogue_context(model)) and "杭州" not in str(dialogue_context(model))
    tool_reply(model, "chat", answer="我会先核对规格。")
    send("now", "接下来呢")
    assert "台州林虹" in str(dialogue_context(model)) and "杭州" not in str(dialogue_context(model))
    main.delete_task(task["id"], setup[1])
    send("after", "刚才那单呢")
    assert "台州林虹" not in str(dialogue_context(model))
    assert not quotes.get_all() and not render.called


def test_brain_rejects_untrusted_actions_and_repeated_reads(preview, setup, quotes, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.return_value = decision(inspect=[{"kind": "order", "keys": ["dh"]}])
    reply = send("loop", "想听听你的想法").json()["reply"]
    assert model.await_count == 2 and "未执行" in reply
    model.return_value = batch_response()
    assert "未执行" in send("forged", "没让你报价").json()["reply"]
    tool_reply(model, "confirm")
    send("bad", "你看着办")
    model.side_effect = TimeoutError()
    assert "超时" in send("error", "帮我报个价").json()["reply"]
    with wx.db() as con:
        assert not con.execute("SELECT * FROM agent_jobs").fetchall()
    assert not render.called and not quotes.get_all()


def test_agent_switch_reprice_recall_and_count(preview, quotes, setup):
    send, render, _, model = preview
    add_single_door(send, model)
    tool_reply(model, "price", target={"customer": "张老板"}, unitPrice=1500)
    before = model.await_count
    offer = send("reprice", "张老板那个门按1500重新算一下").json()["reply"]
    assert "已切换" in offer and "杭州张老板" in offer and "6480 元" in offer
    assert model.await_count == before + 1
    messages = model.call_args.kwargs["json"]["messages"]
    assert "quote_info" in messages[0]["content"]
    assert "杭州张老板" not in messages[1]["content"]
    assert not quotes.get_all()
    assert send("ok", "确认报价").headers["x-door-quote"] == "1"
    assert send("again", "确认报价").headers["x-door-quote"] == "1"
    assert "5184" in send("other-rate", "单价1200").json()["reply"]
    send("no", "取消")
    tool_reply(model, "quote_info", target={"door": "对开门"})
    reply = send("amount", "刚才那个对开门多少钱来着").json()["reply"]
    assert "6480 元" in reply and "1500 元/㎡" in reply and "5184" not in reply
    tool_reply(model, "price", unitPrice=1200)
    assert "5184 元" in send("follow-up", "那按1200呢？").json()["reply"]
    send("decline", "取消")
    send("wang", "切换到王老板")
    tool_reply(model, "price", target={"customer": "张老板"}, unitPrice=1500)
    assert "6480 元" in send("with-unit", "张老板那个门按1500/平方重新算").json()["reply"]
    send("decline2", "取消")
    tool_reply(model, "quote_count", target={"day": "今天"})
    assert "1 份" in send("count", "今天我一共做了几份报价").json()["reply"]
    tool_reply(model, "quote_image", target={"customer": "张老板"})
    assert send("image", "把张老板之前那张价格表再发我看看").content == b"quote-jpeg"
    assert len(quotes.get_all()) == 1
    assert len(setup[0].get(PATH + "/drafts").json()["items"]) == 2
    render.assert_not_called()


def test_agent_previous_compare_date_and_dimension_change(preview, setup):
    send, _, _, model = preview
    add_single_door(send, model)
    tool_reply(model, "compare")
    diff = send("diff", "这两份订单有什么区别").json()["reply"]
    assert "王老板" in diff and "杭州张老板" in diff and "门框总宽：① 870 / ② 1800" in diff
    context = json.loads(json.loads(model.call_args.kwargs["json"]["messages"][1]["content"])["context"])
    assert [item["current"] for item in context["recent"]] == [True, False]
    tool_reply(model, "open", target={"previous": True})
    assert "杭州张老板" in send("prev", "回到刚才那份吧").json()["reply"]
    with wx.db() as con:
        con.execute("UPDATE drafts SET updated=updated-86400 WHERE active=0")
    tool_reply(model, "open", target={"day": "昨天"})
    assert "王老板" in send("day", "不对，我说的是昨天那个").json()["reply"]
    tool_reply(model, "resize", axis="dh", delta=100)
    reply = send("adjust", "其他不变，高度增加100").json()["reply"]
    assert "2120 → 2220 mm" in reply
    assert send("adjust", "其他不变，高度增加100").json()["reply"] == reply
    assert "修改记录已保存" in send("confirm-height", approval(reply)).json()["reply"]
    assert "870 × 2220" in setup[0].get(PATH + "/drafts").json()["items"][0]["dimensions"]
    tool_reply(model, "resize", axis="dh", delta=-50)
    assert "2220 → 2170" in send("minus", "再把门框高度减少50毫米").json()["reply"]
    tool_reply(model, "front", target={"customer": "张老板"})
    prompt = send("front", "给张老板出个正面有彩色实景的单子").json()["reply"]
    assert "需渲染正面" in prompt and "杭州张老板" in prompt
    setup[0].app.state.render_weixin_sheet.assert_not_called()


def test_agent_bad_arguments_cannot_save_render_or_edit(preview, quotes, setup):
    send, render, _, model = preview
    assert "待确认" in send("quote", "单价1000").json()["reply"]
    for i, (text, name, args) in enumerate([
        ("把这份存一下", "confirm", {}),
        ("再帮我算算", "price", {"unitPrice": 1100}),
        ("按1200再算", "price", {"unitPrice": 999}),
        ("上次那个客户的单子", "sheet", {"target": {"customer": "张老板"}}),
        ("生成不存在的客户的报价单", "quote_image", {}),
        ("杭州张老板的单子", "sheet", {"target": {}}),
        ("明天再看吧", "open", {"target": {"day": "昨天"}}),
        ("把高度增加100", "resize", {"axis": "dh", "delta": -100}),
        ("假如高度增加100呢", "resize", {"axis": "dh", "delta": 100}),
        ("把高度增加100厘米", "resize", {"axis": "dh", "delta": 100}),
        ("查看他上次的", "quote_image", {"draft_id": "invalid"}),
    ]):
        tool_reply(model, name, **args)
        reply = send(f"bad{i}", text).json()["reply"]
        assert "已更新" not in reply and "报价合计" not in reply and "需渲染" not in reply
    assert "没有有效" in send("expired", "确认报价").json()["reply"]
    assert "1800 × 2400" in setup[0].get(PATH + "/drafts").json()["items"][0]["dimensions"]
    assert not quotes.get_all()
    setup[0].app.state.render_weixin_sheet.assert_not_called()
    render.assert_not_called()


def test_agent_upgrade_preserves_receipts_and_checks_web_edits(preview, quotes):
    send, _, _, model = preview
    send("offer", "单价1000")
    send("approve", "确认报价")
    # Simulate the previous schema: only quote_offers had a record of the confirmed version.
    with sqlite3.connect(wx.DATABASE) as con:
        con.execute("DROP TABLE quote_log")
        con.execute("DROP TABLE focus")
    tool_reply(model, "quote_count")
    assert "1 份" in send("count", "今天保存了几份报价").json()["reply"]
    send("next", "单价1200")
    send("cancel", "取消报价")
    tool_reply(model, "quote_info")
    assert "4320 元" in send("price", "上次总价多少钱").json()["reply"]
    saved = quotes.get_by_id(1)
    saved["doorGroups"][0]["items"][0]["unitPrice"] = 999
    quotes.update(1, saved)
    assert "删除或修改" in send("check", "上次总价多少钱").json()["reply"]
    assert len(quotes.get_all()) == 1


def test_agent_lookup_and_per_customer_comparison(preview, setup):
    send, _, _, model = preview
    add_single_door(send, model)
    tool_reply(model, "compare", target={"customer": "张老板"}, other={"customer": "王老板"})
    reply = send("compare", "张老板和王老板的单子有什么区别").json()["reply"]
    assert "门框总宽：① 1800 / ② 870" in reply
    assert "王老板" in send("original", "查看草稿").json()["reply"]
    payload = {"fields": {}, "lookup": ["ys", "dw", "unknown"], "questions": [],
               "tool": {"name": "lookup", "target": {"customer": "张老板"}}}
    model.return_value = {"choices": [{"message": {"content": json.dumps(payload)}}]}
    reply = send("lookup", "查一下张老板的门什么颜色，多宽").json()["reply"]
    assert "杭州张老板" in reply and "颜色：2号色" in reply and "门框总宽：1800" in reply and "unknown" not in reply
    assert len(setup[0].get(PATH + "/drafts").json()["items"]) == 2


def test_agent_ambiguous_suffix_and_rebinding(preview, quotes, setup):
    send, _, _, model = preview
    send("offer", "单价1000")
    send("approve", "确认报价")
    add_single_door(send, model, "宁波张老板")
    tool_reply(model, "price", target={"customer": "张老板"}, unitPrice=1200)
    reply = send("multi", "张老板那扇按1200重新算").json()["reply"]
    assert "多份" in reply and "杭州张老板" in reply and "宁波张老板" in reply
    client, user, *_ = setup
    wx.unbind(user)
    send("rebind", client.post(PATH + "/code").json()["command"])
    tool_reply(model, "quote_count")
    assert "0 份" in send("count", "今天我做了几份报价").json()["reply"]
    tool_reply(model, "quote_image", target={"customer": "张老板"})
    assert "多份" in send("bad", "张老板的价格表再发我").json()["reply"]
    assert len(quotes.get_all()) == 1


def test_quote_confirmation_matches_preview_and_never_saves_twice(preview, quotes, monkeypatch):
    import main
    send, render, _, model = preview
    task_id = send("line", "生成线稿").headers["x-door-task"]
    monkeypatch.setattr(pricing.accessory_db, "get_all", lambda: [
        {"id": 1, "name": "三维可调合页 对开", "unit": "套", "unitPrice": 80, "category": "合页"}])
    preview_text = send("offer", "这个报价生成一个 单价1000/平方").json()["reply"]
    assert preview_text.startswith("【产品报价单 · 待确认】\n客户名称：杭州张老板\n项目名称：未填写\n报价日期：")
    assert "门型：对开门　开向：右外开\n正反面款式：平板" in preview_text
    assert "门框尺寸：1800 × 2400 mm\n计价尺寸：1800 × 2400 mm" in preview_text
    assert "【单樘明细】\n01　门体（外围面积）\n4.3200 ㎡ × 1000 元/㎡ = 4320 元" in preview_text
    assert "02　三维可调合页 对开\n1 套 × 80 元/套 = 80 元" in preview_text
    assert "单樘小计：4400 元\n订购数量：1 樘\n报价合计：4400 元" in preview_text
    assert "确认报价" in preview_text and not quotes.get_all()
    assert send("view", "查看报价").json()["reply"] == preview_text
    assert main.task_db.get_task(task_id)["quote_status"] == "未报价"
    pricing.jpeg.assert_not_called()
    monkeypatch.setattr(pricing.accessory_db, "get_all", lambda: [])
    response = send("ok", "确认报价")
    assert response.content == b"quote-jpeg" and response.headers["x-door-quote"] == "1"
    assert main.task_db.get_task(task_id)["quote_status"] == "已报价"
    assert "已保存" in send("ok", "确认报价").json()["reply"]
    assert send("repeat", "确认报价").content == b"quote-jpeg"
    assert send("view2", "查看报价单").content == b"quote-jpeg"
    assert len(quotes.get_all()) == 1
    saved = quotes.get_by_id(1)
    group, = saved["doorGroups"]
    assert saved["customerName"] == "杭州张老板" and group["taskId"] == task_id
    assert [r["unitPrice"] for r in group["items"]] == [1000, 80]
    assert model.await_count == 2
    render.assert_not_called()


def test_quote_preview_labels_different_styles_and_project(preview, quotes):
    send, _, _, model = preview
    text = "项目名称湖畔花园，正面拼接模压竖条，反面平板"
    answer(model, text, gdmc="湖畔花园", zmks="拼接模压竖条", fmks="平板")
    confirm_change(send, "edit", text)
    info = send("price", "单价1000/平方").json()["reply"]
    assert "项目名称：湖畔花园" in info
    assert "正面款式：拼接模压竖条\n反面款式：平板" in info
    assert "正反面款式" not in info
    assert "尚未保存" in info and "5 分钟内" in info and "“取消”" in info
    assert not quotes.get_all()


BUNDLE = "报价单价按1500每平，铝胶滑盖拉手和安智杰指纹锁按2000元一套，其他的不需要报价。"


def web_drawing(setup, customer="台州林虹", width=1800):
    import main
    draft = setup[0].get(PATH + "/drafts").json()["items"][0]
    fields = setup[0].get(PATH + "/drafts/" + draft["id"]).json()["fields"]
    form = wx.review(fields, []).form
    form.update(dhdw=customer, dw=width, dh=2980, ddh="WX-081", gdmc="东区大门", customCadDetail="raw-only")
    return main.create_task(main.TaskCreateRequest(params=form, ref_text="私人备注不传微信"), setup[1])


def cad_path(reply):
    token = re.search(r"\?wx=dxf-([0-9a-f]{32})", reply)
    assert token, reply
    return PATH + "/cad/" + token[1]


@pytest.fixture
def browser_assistant(setup, preview, monkeypatch, tmp_path):
    import assistant_routes
    import main
    client, user, model, _ = setup
    client.app.include_router(assistant_routes.router)
    client.app.state.create_assistant_task = main._create_assistant_task
    monkeypatch.setattr(wx, "WEB_DATABASE", tmp_path / "web.db")
    monkeypatch.setattr(door_intake.ai_config_db, "get", lambda: dict(
        baseUrl="https://example.invalid", apiKey="test", model="web-model", weixinMode="custom",
        weixinBaseUrl="https://chat.invalid", weixinKey="test", weixinModel="other-model"))
    task = web_drawing(setup)
    def send(text, **extra):
        stamp = client.get("/api/assistant/state").json()["stamp"]
        result = client.post("/api/assistant/message", headers={"Accept": "application/json, image/jpeg"},
                             json={"stamp": stamp, "text": text, "mid": wx.secrets.token_hex(8), **extra})
        assert result.status_code == 200, result.text
        return result.json()
    return task, send


@pytest.fixture
def central(browser_assistant, setup, monkeypatch):
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    task, web = browser_assistant
    client, user, model, send = setup
    def state():
        return client.get("/api/assistant/state").raise_for_status().json()
    return task, web, send, model, state


def test_central_roundtrip_trial_and_saved_quote(central, setup, quotes):
    task, web, send, model, state = central
    client, user, *_ = setup
    old = state()
    send("choose", "ERP #" + task["id"])
    tool_reply(model, "price", unitPrice=1500)
    assert "8046 元" in send("rate", "内部先核算，每平1500，口头暗号甲").json()["reply"]
    before = state()
    assert before["order"]["id"] == task["id"] and not before["order"]["actions"]
    assert not before["turns"] and not before["deliveries"]
    assert client.post("/api/assistant/message", json={"stamp":old["stamp"], "mid":"oldstamp", "text":"确认报价"},
                       headers={"Accept":"image/jpeg"}).status_code == 409
    user["uid"] = "B"
    assert state()["order"] is None and not state()["turns"]
    user["uid"] = "A"
    tool_reply(model, "quote_edit", edits=[{"op":"add", "label":"上楼费", "unit":"套", "price":300}])
    result = web("上楼费也算上，300一套，暗号乙")
    assert "8346 元" in result["turns"][-1]["answer"], result
    assert "暗号甲" not in str(model.call_args) and "暗号甲" not in str(result)
    assert not send("stale-price", "确认报价").headers.get("x-door-quote")
    assert not quotes.get_all()
    tool_reply(model, "quote_edit", edits=[{"op":"set", "target":"上楼费", "price":500}])
    reply = send("edit", "刚加的上楼费改成五百").json()["reply"]
    assert "8546 元" in reply and "上楼费" in reply, reply
    assert "暗号乙" not in str(model.call_args)
    assert send("save-now", "确认报价").headers["x-door-quote"] == "1"
    tool_reply(model, "quote_info")
    result = web("刚才保存那份的报价总额是多少")
    assert "8546 元" in result["turns"][-1]["answer"], result
    assert len(quotes.get_all()) == 1
    with wx.db() as con:
        state_json = str([dict(r) for r in con.execute("SELECT * FROM hub.checkpoints")])
        assert all(x not in state_json for x in ("暗号", "私人备注", "request_key", "raw-only", "weixinRequest"))


def test_central_price_slot_and_multi_customer(central, setup, quotes):
    task, web, send, model, state = central
    other = web_drawing(setup, "海棠木作", 1600)
    web("ERP #" + task["id"])
    tool_reply(model, "quote_image")
    assert "每平方" in web("这份报价单发我")["turns"][-1]["answer"]
    reply = send("amount", "1480").json()["reply"]
    assert "1480 元" in reply and "台州林虹" in reply, reply
    send("other", "ERP #" + other["id"])
    assert state()["order"]["id"] == other["id"]
    tool_reply(model, "price", unitPrice=900)
    assert "4291 元" in web("每平900先算一下")["turns"][-1]["answer"]
    tool_reply(model, "resume", target={"customer":"林虹"})
    reply = send("back", "接着林虹未完成的报价").json()["reply"]
    assert "1480 元" in reply and "海棠木作" not in reply, reply
    assert state()["order"]["id"] == task["id"] and not quotes.get_all()


def test_central_drawing_versions_and_render(central, setup, quotes, preview):
    import main
    task, web, send, model, state = central
    web("ERP #" + task["id"])
    model.side_effect = [
        decision(inspect=[{"kind":"estimate","unitPrice":1500,"evidence":"每平1500"},
                          {"kind":"estimate","changes":{"dw":{"add":100}},"unitPrice":1500,"evidence":"每平1500"}]),
        decision(tool={"name":"deliver","outputs":[{"ref":"v2","format":"estimate"},{"ref":"v1","format":"estimate"}]}),
        decision(inspect=[{"kind":"recent_plans"}]),
        decision(inspect=[{"kind":"draft","ref":"v1","changes":{"dh":{"add":-50}}}]),
        decision(tool={"name":"sheet","ref":"v3"}),
    ]
    result = web("原样跟加宽100各算一份，每平1500，宽的排前头")
    assert "方案试算" in result["turns"][-1]["answer"]
    assert send("sheet", "第一份再矮五公分，出临时线稿").content == b"jpg"
    form = setup[0].app.state.render_weixin_sheet.call_args.args[0]
    assert (form["dw"], form["dh"]) == (1900, 2930)
    model.side_effect = None
    tool_reply(model, "effect")
    assert "确认" in send("img", "生成效果图").json()["reply"]
    assert not state()["order"]["actions"] and not state()["deliveries"]
    preview[1].assert_not_called()
    assert send("approved", "确认").content.startswith(b"\xff\xd8")
    tool_reply(model, "edit")
    result = web("刚才那张效果图颜色再深一点")
    assert "确认生成效果图" in result["order"]["actions"], result
    assert "上一版" in result["turns"][-1]["answer"]
    assert not main.task_db.get_task(task["id"])["history"] and not quotes.get_all()
    preview[1].assert_called_once()


@pytest.mark.parametrize("change", ["unbind", "edit", "delete", "expire"])
def test_central_stale_or_unbound_never_rehydrates(central, setup, quotes, change):
    import main
    task, _, send, model, state = central
    send("choose", "ERP #" + task["id"])
    tool_reply(model, "price", unitPrice=1300)
    assert "报价合计" in send("estimate", "每平1300先算下").json()["reply"]
    if change == "unbind":
        setup[0].delete(PATH + "/binding").raise_for_status()
    elif change == "delete":
        main.task_db.delete_task(task["id"])
    elif change == "expire":
        with wx.db() as con:
            con.execute("UPDATE hub.checkpoints SET updated=0")
    else:
        main.task_db.update_task(task["id"], {"params":dict(task["params"], dw=2200)})
    assert not state()["order"] and not state()["turns"] and not quotes.get_all()


@pytest.mark.parametrize("duplicate", [False, True])
def test_central_explicit_current_customer_without_repeated_target(central, setup, quotes, duplicate):
    task, web, send, model, state = central
    send("choose", "ERP #" + task["id"])
    if duplicate:
        web_drawing(setup, width=1600)
    tool_reply(model, "quote_image")
    result = web("台州林虹的报价单拿给我看看。")
    answer = result["turns"][-1]["answer"]
    if duplicate:
        assert "多份" in answer and "每平方米" not in answer, answer
    else:
        assert "每平方米" in answer and result["order"]["quoteStage"] == "待补门体单价", answer
    assert not quotes.get_all()


@pytest.mark.parametrize("dimension", [False, True])
def test_central_single_trial_handoff(central, quotes, dimension):
    task, web, send, model, state = central
    web("ERP #" + task["id"])
    estimate = {"kind":"estimate", "unitPrice":1500, "evidence":"每平1500"}
    if dimension:
        estimate["changes"] = {"dw":{"add":100}}
    model.side_effect = [
        decision(inspect=[estimate]),
        decision(tool={"name":"deliver","outputs":[{"ref":"v1","format":"estimate"}]}),
    ]
    result = web(("加宽100，" if dimension else "") + "门体按每平1500先试算一份。")
    assert "方案试算" in result["turns"][-1]["answer"] and not result["order"]["actions"]
    if dimension:
        assert not result["order"]["quoteStage"]
        return
    assert result["order"]["quoteStage"] == "试算未保存"
    model.side_effect = None
    tool_reply(model, "quote_edit", edits=[{"op":"add","label":"搬运费","unit":"趟","price":200,"quantity":1}])
    reply = send("add", "刚才那份试算，额外列一项搬运费，一趟两百元，先不要保存。").json()["reply"]
    assert "8246 元" in reply and "搬运费" in reply, reply
    tool_reply(model, "quote_edit", edits=[{"op":"set","target":"搬运费","price":300}])
    result = web("把刚才加的搬运费改成每趟三百，其他照旧。")
    assert "8346 元" in result["turns"][-1]["answer"], result
    assert not quotes.get_all()


def test_central_deleted_quote_cannot_be_retrieved(central, quotes):
    task, web, send, model, state = central
    send("choose", "ERP #" + task["id"])
    tool_reply(model, "price", unitPrice=1500)
    assert "8046 元" in send("calc", "每平1500先算下").json()["reply"]
    assert send("save", "确认报价").headers["x-door-quote"] == "1"
    quotes.delete(1)
    assert state()["order"]["quoteStage"] == ""
    response = web("查看报价单")
    assert "image" not in response and "8046" not in str(response) and not quotes.get_all()


def test_central_unsynced_intake_stays_private(central, setup):
    task, web, send, model, state = central
    answer(model, "私有草稿甲", dhdw="私有草稿甲")
    assert "请补充" in send("partial", "新单：私有草稿甲").json()["reply"]
    assert not state()["order"] and not state()["turns"]
    web("ERP #" + task["id"])
    assert "私有草稿甲" in send("read", "查看草稿").json()["reply"]
    with wx.db() as con:
        assert "私有草稿甲" not in str([dict(r) for r in con.execute("SELECT * FROM hub.checkpoints")])
    assert state()["order"]["id"] == task["id"]


def test_central_blank_web_chat_then_reopen(central, setup, quotes):
    task, web, send, model, state = central
    send("select", "ERP #" + task["id"])
    tool_reply(model, "price", unitPrice=1500, instruction="每平1500先看下", evidence="每平1500")
    result = web("每平1500先看下，别存")
    assert "8046 元" in result["turns"][-1]["answer"] and not quotes.get_all(), result
    blank = setup[0].post("/api/assistant/reset", json={"stamp":result["stamp"]}).json()
    assert not blank["order"] and not blank["turns"] and not state()["order"]
    web("ERP #" + task["id"])
    result = web("查看报价单")
    assert "8046 元" in result["turns"][-1]["answer"] and len(result["turns"]) == 2, result
    assert "确认报价" in result["order"]["actions"] and not quotes.get_all()


def test_central_switch_during_inference(central, setup, quotes):
    task, web, send, model, state = central
    other = web_drawing(setup, "海棠木作", 1600)
    web("ERP #" + task["id"])
    async def delayed(*args, **kwargs):
        switched = web("ERP #" + other["id"])
        assert switched["order"]["id"] == other["id"]
        return decision(tool={"name":"price", "unitPrice":1500})
    model.side_effect = delayed
    assert send("slow", "这单门体按每平1500算一份报价").status_code == 409
    assert state()["order"]["id"] == other["id"]
    with wx.db() as con:
        assert not con.execute("SELECT 1 FROM quote_offers").fetchone()
    assert not quotes.get_all()


def test_central_revision_requires_origin_and_audit(central, setup):
    import main
    task, web, send, model, state = central
    web("ERP #" + task["id"])
    model.side_effect = [decision(tool={"name":"revise"}),
                         decision(fields={"sm":{"value":"内侧打胶", "quote":"内侧打胶"}})]
    response = web("原单车间批注改成内侧打胶")
    code = approval(response["turns"][-1]["answer"])
    assert "已修改 ERP 原单" not in send("wrong", code).json()["reply"]
    assert not main.task_db.get_task(task["id"])["history"]
    assert "已修改 ERP 原单" in web(code)["turns"][-1]["answer"]
    assert "内侧打胶" in send("check", "查看草稿").json()["reply"]
    history = main.task_db.get_task(task["id"])["history"]
    assert len(history) == 1 and "网页助手" in str(history)


def test_browser_assistant_context_and_permissions(browser_assistant, setup):
    task, send = browser_assistant
    client, user, model, weixin = setup
    model.reset_mock()
    assert not client.get("/api/assistant/state").json()["order"]
    first = send("ERP #" + task["id"])
    assert first["order"]["customer"] == "台州林虹"
    tool_reply(model, "sheet")
    sheet = send("给我出这樘的图", page="图纸绘制")
    assert sheet["image"].startswith("data:image/jpeg;base64,")
    assert model.call_args.kwargs["json"]["model"] == "web-model"
    assert dialogue_context(model)["workspace"] == "图纸绘制"
    assert "raw-only" not in str(model.call_args) and "杭州张老板" not in str(model.call_args)
    assert "杭州张老板" in weixin("check-wx", "查看草稿").json()["reply"]
    assert client.post("/api/assistant/reset", json={"stamp": first["stamp"]}).status_code == 409
    user["uid"] = "B"
    assert client.get("/api/assistant/state").json()["turns"] == []
    assert client.post("/api/assistant/reset", json={"stamp": sheet["stamp"]}).status_code == 409
    user["role"] = "初审员"
    assert client.get("/api/assistant/state").status_code == 403


def test_browser_assistant_navigation_and_revision(browser_assistant, setup):
    import main
    task, send = browser_assistant
    client, user, model, _ = setup
    model.return_value = {"choices":[{"message":{"content":json.dumps(
        {"navigate":"报价系统", "target":{"customer":"林虹"}})}}]}
    result = send("打开林虹的报价页")
    assert result["destination"] == {"page":"报价系统", "id":task["id"]}, result
    model.side_effect = [decision(tool={"name":"revise"}),
                         decision(fields={"sm":{"value":"内侧打胶", "quote":"内侧打胶"}})]
    preview = send("原单批注改成内侧打胶")
    command = approval(preview["turns"][-1]["answer"])
    assert not main.task_db.get_task(task["id"])["history"]
    assert "已修改 ERP 原单" in send(command)["turns"][-1]["answer"]
    saved = main.task_db.get_task(task["id"])
    assert "网页助手" in str(saved["history"]) and saved["params"]["sm"] == "内侧打胶"
    assert "已修改 ERP 原单" not in send(command)["turns"][-1]["answer"]
    result = client.post("/api/assistant/reset", json={"stamp":client.get("/api/assistant/state").json()["stamp"]})
    assert not result.json()["turns"] and not result.json()["order"]
    assert len(main.task_db.load_all_tasks()) == 2


def test_browser_assistant_quote_and_render(browser_assistant, setup, quotes, preview):
    task, send = browser_assistant
    client, _, model, _ = setup
    send("ERP #" + task["id"])
    tool_reply(model, "price", unitPrice=1500)
    reply = send("门体1500一平先让我看看")
    assert "报价合计" in reply["turns"][-1]["answer"]
    assert not quotes.get_by_id(1)
    assert "image" in send("确认报价")
    assert quotes.get_by_id(1)["doorGroups"][0]["taskId"] == task["id"]
    tool_reply(model, "effect")
    assert "确认" in send("这单正面渲染一下")["turns"][-1]["answer"]
    preview[1].assert_not_called()
    ticket, = send("确认")["deliveries"]
    setup[1]["uid"] = "B"
    assert client.post("/api/assistant/delivery/" + ticket).json() == {"status":"stale"}


def test_browser_assistant_delivery_follows_one_customer(browser_assistant, setup, quotes, preview):
    task, send = browser_assistant
    other = web_drawing(setup, "海棠木作", 1600)
    model = setup[2]
    send("ERP #" + task["id"])
    tool_reply(model, "effect")
    assert "确认生成效果图" in send("看下正面效果")["order"]["actions"]
    model.side_effect = [
        decision(inspect=[{"kind":"estimate", "target":{"customer":"海棠木作"}, "unitPrice":1500, "evidence":"一平一千五"}]),
        decision(tool={"name":"deliver", "outputs":[{"ref":"v1", "format":"estimate"}]}),
    ]
    result = send("林虹的先别做，换海棠木作那樘，一平一千五，不用存")
    answer = result["turns"][-1]["answer"]
    assert "方案试算" in answer and "海棠木作" in answer, answer
    assert result["order"]["id"] == other["id"]
    assert "确认生成效果图" not in result["order"]["actions"]
    assert "确认报价" not in result["order"]["actions"]
    assert "确认生成效果图" not in send("ERP #" + task["id"])["order"]["actions"]
    assert not quotes.get_all() and not preview[1].called


def test_browser_assistant_repair_uses_schema_without_echoing_inputs(browser_assistant, setup):
    _, send = browser_assistant
    model = setup[2]
    query = {"view":"list", "status":["待绘制"]}
    model.side_effect = [
        decision(tool={"name":"tasks", "query":dict(query, quote=["untrusted-value"])}),
        decision(tool={"name":"tasks", "query":dict(query, quote="未报价")}),
    ]
    result = send("把没报过价的待绘制任务列一下")
    feedback = dialogue_context(model)["agent"]["observations"][-1]["error"]
    assert "query.quote" in feedback and "未报价" in feedback and "已报价" in feedback
    assert "untrusted-value" not in feedback
    answer = result["turns"][-1]["answer"]
    assert "未报价" in answer and "待绘制" in answer and "台州林虹" in answer, answer


def test_browser_assistant_web_drafts_are_not_auto_published(browser_assistant, setup):
    import main
    _, send = browser_assistant
    model = setup[2]
    text = "杭州李老板 1800×2400 对开门 2号色"
    answer(model, text, dhdw="杭州李老板", product_name="不锈钢镀铜门", sl="1", door_type="对开门", dw=1800, dh=2400,
           sel_kx="右开", sel_nk="外开", has_outer=False, mshd=90, ys="2号色", zmks="平板", fmks="平板",
           zmls="标配", fmls="标配", st_val="霸王锁体", sel_hys="三维可调合页", fingerprint_lock="无")
    draft = send("新单：" + text)
    assert draft["order"] and draft["order"]["customer"] == "杭州李老板" and not draft["order"]["id"], draft
    assert len(main.task_db.load_all_tasks()) == 2
    assert send("同步到ERP")["order"]["id"]
    send("同步到ERP")
    assert len(main.task_db.load_all_tasks()) == 3


def test_workbench_editable_cad_and_owner_scope(preview, setup, monkeypatch):
    import main
    client, user, model, send = setup
    task = web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "dxf", target={"customer":"林虹"}, changes={"dw":{"add":100}})
    text = "我想自己改林虹的图，宽放大100，给我CAD源文件，先别写回"
    reply = send("cad", text).json()["reply"]
    path = cad_path(reply)
    assert "1900" in reply and send("cad", text).json()["reply"] == reply
    details = client.get(path + "/details").json()
    assert details["size"] == "门框 1900 × 2980 mm" and "raw-only" not in str(details)
    user["uid"] = "B"
    assert client.get(path + "/dxf").status_code == 404
    user["uid"] = "A"
    result = client.get(path + "/dxf")
    assert result.status_code == 200 and result.content.rstrip().endswith(b"EOF"), result.content[:150]
    assert b"ENTITIES" in result.content and b"SECTION" in result.content
    assert "no-store" in result.headers["cache-control"] and "attachment" in result.headers["content-disposition"]
    from rendering.cad_sheet_jpg import render_dxf_sheet_jpg
    monkeypatch.setattr(main, "render_dxf_sheet_jpg", lambda src: render_dxf_sheet_jpg(src, output_size=(1188, 840)))
    preview_response = client.get(path + "/preview")
    assert preview_response.status_code == 200, preview_response.content[:150]
    with Image.open(io.BytesIO(preview_response.content)) as image:
        assert image.format == "JPEG" and image.size == (1188, 840)
        assert image.convert("L").getextrema()[0] < 160
    assert main.task_db.get_task(task["id"])["params"] == task["params"]
    main.task_db.update_task(task["id"], {"params":dict(task["params"], dw=2050)})
    # Sync can retire the mirror (404) before the version check (409).
    for kind in ("details", "preview", "dxf"):
        assert client.get(path + "/" + kind).status_code in {404, 409}


@pytest.mark.parametrize("change", ["expired", "deleted", "during_export"])
def test_workbench_cad_rechecks_before_delivery(preview, setup, monkeypatch, change):
    import main
    client, _, model, send = setup
    task = web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "dxf", target={"customer":"林虹"})
    path = cad_path(send("export", "给林虹的 DXF").json()["reply"])
    executor = client.app.state.drawing_executor = Mock()
    executor.preview.return_value = b"jpeg"
    assert client.get(path + "/preview").content == b"jpeg"
    if change == "expired":
        with wx.db() as con:
            con.execute("UPDATE cad_links SET expires=0")
    elif change == "deleted":
        main.task_db.delete_task(task["id"])
    else:
        def export(form):
            assert form["dw"] == 1800
            main.task_db.delete_task(task["id"])
            return b"stale drawing"
        executor.export_dxf.side_effect = export
    resp = client.get(path + "/dxf")
    assert resp.status_code in {404, 409} and b"stale drawing" not in resp.content
    assert executor.export_dxf.call_count == int(change == "during_export")


def test_workbench_branch_try_price_and_deliver_selected_versions(preview, setup, quotes, monkeypatch):
    client, _, model, send = setup
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.side_effect = [
        decision(inspect=[{"kind":"order","keys":["dw","dh"]}]),
        decision(inspect=[{"kind":"draft"}]),
        decision(inspect=[{"kind":"draft","ref":"v1","changes":{"dw":{"add":100}}}]),
        decision(inspect=[{"kind":"estimate","ref":"v1","unitPrice":1500,"evidence":"每平1500"}]),
        decision(inspect=[{"kind":"estimate","ref":"v2","unitPrice":1500,"evidence":"每平1500"}]),
        decision(tool={"name":"deliver","outputs":[{"ref":"v3","format":"estimate"},
                                                    {"ref":"v4","format":"estimate"},{"ref":"v2","format":"dxf"}]}),
    ]
    reply = send("try", "原图跟加宽100的两种都按每平1500算下，宽的给我可编辑图，先别存").json()["reply"]
    path = cad_path(reply)
    assert "确认报价" not in reply and reply.count("方案试算") == 2
    context = dialogue_context(model)["agent"]
    assert "estimate" in context["tools"] and model.await_count == 6
    assert [r["total"] for r in context["observations"][-2:]] == [6480, 6840]
    assert "1900" in client.get(path + "/details").json()["size"]
    with wx.db() as con:
        original = json.loads(con.execute("SELECT content FROM drafts WHERE active=1").fetchone()[0])
        assert wx.review_order(original).form["dw"] == 1800
        assert not con.execute("SELECT * FROM agent_jobs").fetchall()
    assert not quotes.get_all()
    preview[1].assert_not_called()


def test_workbench_single_turn_trial_sheet_real_cad(preview, setup, monkeypatch):
    import main
    from rendering.cad_sheet_jpg import render_dxf_sheet_jpg
    send, render, _, model = preview
    app = setup[0].app.state
    task = web_drawing(setup)
    monkeypatch.setattr(main, "render_dxf_sheet_jpg", lambda src: render_dxf_sheet_jpg(src, output_size=(1188, 840)))
    app.render_weixin_sheet = Mock(wraps=main._weixin_sheet)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    tool_reply(model, "sheet", target={"customer":"林虹"}, changes={"dw":{"add":100}})
    image = send("one-turn", "林虹的横向多留十公分，试画一张，不进生产")
    assert image.headers["content-type"] == "image/jpeg", image.content[:300]
    with Image.open(io.BytesIO(image.content)) as decoded:
        assert decoded.size == (1188, 840) and decoded.convert("L").getextrema()[0] < 160
    assert app.render_weixin_sheet.call_args.args[0]["dw"] == 1900
    assert main.task_db.get_task(task["id"])["params"] == task["params"]
    model.assert_awaited_once()
    render.assert_not_called()


def test_workbench_temporary_sheet_batch_reuses_only_order(preview, setup, monkeypatch):
    send, _, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.return_value = decision(steps=[
        {"text":"林虹临时画个宽1950的","tool":{"name":"sheet","target":{"customer":"林虹"},"changes":{"dw":1950}}},
        {"text":"再帮这家出个高2800的CAD","sameAs":1,"tool":{"name":"dxf","changes":{"dh":2800}}},
    ])
    reply = send("two-files", "林虹临时画个宽1950的，再帮这家出个高2800的CAD").json()["reply"]
    path = cad_path(reply)
    assert setup[0].get(path + "/details").json()["size"] == "门框 1800 × 2800 mm"
    assert send("fetch", re.search(r"取线稿 \d{6}", reply)[0]).content == b"jpg"
    form = setup[0].app.state.render_weixin_sheet.call_args.args[0]
    assert (form["dw"], form["dh"]) == (1950, 2980)


def test_workbench_trial_sheet_unverified_dimension_keeps_original(preview, setup, monkeypatch):
    send, _, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "sheet", changes={"dw":2500})
    reply = send("unknown-size", "让它稍微宽些，来张临时的图").json()["reply"]
    assert "未生成" in reply and "原单未改" in reply, reply
    setup[0].app.state.render_weixin_sheet.assert_not_called()
    with wx.db() as con:
        assert not con.execute("SELECT 1 FROM agent_plans").fetchone()


def test_workbench_recent_plan_groups_are_bounded_and_not_transferable(preview, setup, monkeypatch):
    send, _, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    for width in [1850, 1950, 2050, 2150]:
        tool_reply(model, "sheet", changes={"dw":width})
        assert send(f"group-{width}", f"看下宽{width}的线稿").content == b"jpg"
    with wx.db() as con:
        items = con.execute("SELECT variants FROM agent_plans ORDER BY rowid").fetchall()
        assert len(items) == 3 and "1850" not in items[0][0]
    model.side_effect = [
        decision(inspect=[{"kind":"recent_plans","group":3}]),
        decision(tool={"name":"dxf","ref":"v1"}),
    ]
    path = cad_path(send("older-group", "倒数第三次看的那个给我可编辑版").json()["reply"])
    assert "1950" in setup[0].get(path + "/details").json()["size"]
    with wx.db() as con:
        con.execute("UPDATE bindings SET generation='another-binding'")
    with wx.db() as con:
        assert not con.execute("SELECT 1 FROM agent_plans").fetchone()


def test_workbench_resume_delivered_estimate_as_modified_sheet(preview, setup, quotes, monkeypatch):
    send, render, _, model = preview
    app = setup[0].app.state
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.side_effect = [
        decision(inspect=[{"kind":"estimate","unitPrice":1500,"evidence":"每平1500"},
                          {"kind":"estimate","changes":{"dw":{"add":100}},"unitPrice":1500,"evidence":"每平1500"}]),
        decision(tool={"name":"deliver","outputs":[{"ref":"v2","format":"estimate"},{"ref":"v1","format":"estimate"}]}),
        decision(inspect=[{"kind":"recent_plans"}]),
        decision(inspect=[{"kind":"draft","ref":"v2","changes":{"dh":{"add":-50}}}]),
        decision(tool={"name":"sheet","ref":"v3"}),
    ]
    reply = send("two-estimates", "原样跟加宽100各算一份，每平1500，宽的排前头").json()["reply"]
    assert reply.index("6840") < reply.index("6480")
    with wx.db() as con:
        assert not con.execute("SELECT 1 FROM cad_links").fetchone()
        before = con.execute("SELECT content FROM drafts WHERE active=1").fetchone()[0]
        variants = json.loads(con.execute("SELECT variants FROM agent_plans").fetchone()[0])
        assert len(variants) == 2 and variants[0]["changes"]["dw"] == 1900
        assert "1500" not in str(variants) and "6480" not in str(variants)
    image = send("shorter", "第二个再矮五公分，我先瞧一眼线稿")
    assert image.content == b"jpg" and "x-door-sync" not in image.headers, image.content[:400]
    form = app.render_weixin_sheet.call_args.args[0]
    assert (form["dw"], form["dh"]) == (1800, 2350) and "非生产单" in form["order_title"]
    context = dialogue_context(model)["agent"]
    assert [v["position"] for v in context["observations"][0]["versions"]] == [1, 2]
    assert context["progress"]["planGroups"] == [2]
    assert "sheet" in context["availableOutputs"]["v3"] and "estimate" not in context["availableOutputs"]["v2"]
    assert "已处理" in send("shorter", "第二个再矮五公分，我先瞧一眼线稿").json()["reply"]
    with wx.db() as con:
        assert con.execute("SELECT content FROM drafts WHERE active=1").fetchone()[0] == before
        assert not con.execute("SELECT 1 FROM agent_jobs").fetchone()
    app.render_weixin_sheet.assert_called_once()
    assert not quotes.get_all() and not render.called


def test_workbench_combined_plan_delivery_tickets_are_independent(preview, setup, quotes, monkeypatch):
    import main
    send, render, _, model = preview
    task = web_drawing(setup)
    before = main.task_db.get_task(task["id"])
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    target = {"customer":"林虹"}
    model.side_effect = [
        decision(inspect=[{"kind":"estimate","target":target,"changes":{"dw":1900},
                           "unitPrice":1600,"evidence":"每平1600"},
                          {"kind":"draft","target":target,"changes":{"dw":2000}}]),
        decision(tool={"name":"deliver","outputs":[{"ref":"v1","format":"estimate"},
                        {"ref":"v1","format":"sheet"},{"ref":"v2","format":"sheet"},{"ref":"v2","format":"dxf"}]}),
    ]
    reply = send("mix", "林虹宽1900跟2000各给张线稿，小的每平1600算下，大的给我CAD").json()["reply"]
    assert "方案试算" in reply and "DXF" in reply, reply
    first, second = re.findall(r"取线稿 \d{6}", reply)
    sheet = setup[0].app.state.render_weixin_sheet
    sheet.assert_not_called()
    with wx.db() as con:
        assert len(json.loads(con.execute("SELECT variants FROM agent_plans").fetchone()[0])) == 2
        assert not con.execute("SELECT 1 FROM agent_outputs WHERE kind='sheet'").fetchone()
    assert "单独发送" in send("forwarded", second, quoted=True).json()["reply"]
    assert send("bigger", second).content == b"jpg"
    assert "失效" in send("again", second).json()["reply"]
    assert send("smaller", first).content == b"jpg"
    forms = [call.args[0] for call in sheet.call_args_list]
    assert [f["dw"] for f in forms] == [2000, 1900]
    assert all(f["dhdw"] == "台州林虹" and "非生产单" in f["order_title"] for f in forms)
    assert main.task_db.get_task(task["id"]) == before
    assert "杭州张老板" in send("active", "查看草稿").json()["reply"]
    assert not quotes.get_all() and not render.called


@pytest.mark.parametrize("reason", ["expire", "clear", "other", "changed"])
def test_workbench_plan_memory_is_scoped_and_cannot_fall_back_to_original(preview, setup, monkeypatch, reason):
    import main
    send, render, _, model = preview
    task = web_drawing(setup)
    send("choose", "查一下台州林虹的订单")
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.side_effect = [
        decision(inspect=[{"kind":"draft", "changes":{"dw":1980}}]),
        decision(tool={"name":"deliver","outputs":[{"ref":"v1","format":"summary"}]}),
    ]
    assert "1980" in send("plan", "宽改1980试试，先看参数").json()["reply"]
    if reason == "expire":
        with wx.db() as con:
            con.execute("UPDATE agent_plans SET expires=0")
    elif reason == "clear":
        send("reset", "清空对话记忆")
    elif reason == "changed":
        main.task_db.update_task(task["id"], {"params": dict(task["params"], dw=2150)})
    else:
        send("other", "切换到杭州张老板")
    model.side_effect = [
        decision(inspect=[{"kind":"recent_plans"}]),
        decision(tool={"name":"sheet"}),
        decision(tool={"name":"clarify", "answer":"想继续哪一版？"}),
    ]
    reply = send("retrieve", "接着上一版出个线稿").json()["reply"]
    assert "1980" not in reply and "取线稿" not in reply, reply
    setup[0].app.state.render_weixin_sheet.assert_not_called()
    assert not render.called


def test_workbench_resume_missing_plan_cannot_substitute_fresh_draft(preview, setup, monkeypatch):
    send, _, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.side_effect = [
        decision(inspect=[{"kind":"recent_plans"}]),
        decision(inspect=[{"kind":"draft"}]),
        decision(tool={"name":"sheet","ref":"v1"}),
        decision(tool={"name":"clarify","answer":"之前试画的那版具体是哪组尺寸？"}),
    ]
    reply = send("no-plan", "按上次试画的那版给我出张图").json()["reply"]
    assert "哪组尺寸" in reply, reply
    setup[0].app.state.render_weixin_sheet.assert_not_called()


def test_workbench_plan_sheet_rechecks_before_sending(preview, setup, monkeypatch):
    import main
    send, _, _, model = preview
    task = web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.side_effect = [
        decision(inspect=[{"kind":"draft","target":{"customer":"林虹"},"changes":{"dw":1950}}]),
        decision(tool={"name":"deliver","outputs":[{"ref":"v1","format":"sheet"}]}),
    ]
    def remove(form):
        assert form["dw"] == 1950
        main.task_db.delete_task(task["id"])
        return b"outdated drawing"
    setup[0].app.state.render_weixin_sheet.side_effect = remove
    result = send("printing", "林虹宽1950临时画一版")
    assert result.status_code == 409 and b"outdated drawing" not in result.content
    with wx.db() as con:
        assert not con.execute("SELECT 1 FROM agent_plans").fetchone()


def test_workbench_audit_and_resume_cad_only_on_same_order(preview, setup, quotes, monkeypatch):
    client, _, model, send = setup
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "dxf", changes={"dw":1950})
    first = cad_path(send("first-version", "宽度做1950的CAD文件").json()["reply"])
    model.side_effect = [
        decision(inspect=[{"kind":"audit"}, {"kind":"recent_cad"}]),
        decision(inspect=[{"kind":"draft","ref":"v1","changes":{"dh":{"add":-50}}}]),
        decision(tool={"name":"deliver","outputs":[{"ref":"v2","format":"dxf"}]}),
    ]
    output = send("second-version", "先帮忙核对下，没问题就接着上一版CAD减高50").json()["reply"]
    second = cad_path(output)
    assert first != second and first.split("/")[-1] not in str(model.call_args)
    assert client.get(first + "/details").json()["size"] == "门框 1950 × 2400 mm"
    assert client.get(second + "/details").json()["size"] == "门框 1950 × 2350 mm"
    observations = dialogue_context(model)["agent"]["observations"]
    assert observations[0]["issues"] == [] and not observations[0]["hasQuote"]
    assert len(observations[1]["versions"]) == 1
    assert not quotes.get_all()


@pytest.mark.parametrize("source,fragment,rate,ok", [
    ("做两版，加宽100，每平1500", "每平1500", 1500, True),
    ("两种都一千四百八一平", "一千四百八一平", 1480, True),
    ("每平1500", "每平150", 150, False),
    ("11500元一平", "1500元一平", 1500, False),
    ("宽1800，算一下", "1800", 1800, False),
    ("宽1800，算一下", "每平1800", 1800, False),
])
def test_workbench_price_evidence(source, fragment, rate, ok):
    assert pricing.trial_rate(source, fragment, rate) is ok


def test_workbench_dimensions_and_atomic_observations():
    import time
    from erp_agent import Session, ToolError
    from weixin_tools import Subject
    for expression in ("放大十公分", "多0.1米", "加 100 毫米", "多１０cm"):
        assert list(wx.cad.dimensions_in(expression)) == [100]
    assert not list(wx.cad.dimensions_in("2号色，100元，2套"))

    session = Session(time.monotonic() + 5)
    session.register("make", Subject, "", lambda _: {"ref":session.store("provisional")})
    session.register("error", Subject, "", lambda _: session.get("missing"))
    with pytest.raises(ToolError):
        session.execute([{"kind":"make"}, {"kind":"error"}])
    with pytest.raises(ToolError):
        session.get("v1")
    assert session.execute([{"kind":"make"}])[0]["ref"] == "v1"


def test_workbench_batch_dxf_and_independent_quote(preview, setup, quotes, monkeypatch):
    client, _, model, send = setup
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    left, right = "林虹的图导成CAD", "张老板按1500每平报价"
    model.return_value = decision(steps=[
        {"text":left, "tool":{"name":"dxf","target":{"customer":"林虹"}}},
        {"text":right, "tool":{"name":"price","unitPrice":1500,"target":{"customer":"张老板"}}},
    ])
    reply = send("export-pair", left + "，" + right).json()["reply"]
    path = cad_path(reply)
    assert client.get(path + "/details").json()["customer"] == "台州林虹"
    assert "杭州张老板" in reply and "确认报价" in reply and not quotes.get_all()
    with wx.db() as con:
        assert "dxf-" not in str([tuple(r) for r in con.execute("SELECT * FROM agent_turns")])


@pytest.mark.parametrize("bad", [
    {"tool":{"name":"deliver","outputs":[{"ref":"v1","format":"dxf"}]}},
    {"inspect":[{"kind":"draft","changes":{"dw":9900}}]},
    {"inspect":[{"kind":"estimate","unitPrice":1800}]},
    {"inspect":[{"kind":"draft","changes":{"dhdw":"林虹"}}]},
    {"inspect":[{"kind":"draft","ref":"v1","target":{"customer":"林虹"}}]},
    {"inspect":[{"kind":"shell","cmd":"open"}]},
    {"tool":{"name":"dxf","changes":{"file":"abc"}}},
])
def test_workbench_cannot_forge_inputs_or_run_unregistered_tools(preview, setup, quotes, monkeypatch, bad):
    _, _, model, send = setup
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.return_value = decision(**bad)
    reply = send("unsafe", "宽1800，先给我看看").json()["reply"]
    assert "?wx=dxf-" not in reply and not quotes.get_all()
    with wx.db() as con:
        assert not con.execute("SELECT * FROM cad_links").fetchall()
    preview[1].assert_not_called()


@pytest.mark.parametrize("chosen,passed", [("v2", True), ("v1", False)])
def test_workbench_doctor_grades_delivered_version_without_live_access(setup, monkeypatch, chosen, passed):
    import asyncio
    import weixin_doctor as doctor
    _, _, model, _ = setup
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    monkeypatch.setattr(wx, "db", Mock(side_effect=AssertionError("live data")))
    monkeypatch.setattr(pricing.accessory_db, "get_all", Mock(side_effect=AssertionError("live catalog")))
    model.side_effect = [
        decision(inspect=[{"kind":"estimate","evidence":"每平1500","unitPrice":1500},
                          {"kind":"estimate","evidence":"每平1500","unitPrice":1500,"changes":{"dw":{"add":100}}}]),
        decision(tool={"name":"deliver","outputs":[{"ref":"v1","format":"estimate"},
                                                    {"ref":"v2","format":"estimate"},{"ref":chosen,"format":"dxf"}]}),
    ]
    logs = []
    assert asyncio.run(doctor.workbench_probe(logs.append)) == passed
    assert any("6480 元" in line for line in logs) and any("6840 元" in line for line in logs)
    assert any("模型等待" in line and "工具和校验" in line for line in logs)
    assert ("实际选了 1800 mm" in "".join(logs)) == (not passed)
    assert [o["total"] for o in dialogue_context(model)["agent"]["observations"]] == [6480,6840]


def test_workbench_probe_accepts_current_subject_without_live_catalog(setup, monkeypatch):
    import asyncio
    import weixin_doctor as doctor
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    monkeypatch.setattr(wx.weixin_tasks, "catalog", Mock(side_effect=AssertionError("live catalog")))
    model = setup[2]
    current = {"customer":"虚构测试客户","door":"对开门"}
    estimate = {"kind":"estimate","unitPrice":1500,"evidence":"每平1500"}
    model.side_effect = [
        decision(inspect=[{"kind":"order","target":current}]),
        decision(inspect=[{**estimate,"target":{"customer":"虚构测试客户"}},
                          {**estimate,"target":{"door":"对开门"},"changes":{"dw":{"add":100}}}]),
        decision(tool={"name":"deliver","outputs":[{"ref":"v1","format":"estimate"},
                                                    {"ref":"v2","format":"estimate"},{"ref":"v2","format":"dxf"}]}),
    ]
    logs = []
    assert asyncio.run(doctor.workbench_probe(logs.append)), logs
    assert model.await_count == 3 and "模型" in logs[0]
    assert all("error" not in item for item in dialogue_context(model)["agent"]["observations"])


def test_workbench_wrapped_reads_finish_without_an_extra_model_turn(setup, monkeypatch):
    import asyncio
    import weixin_doctor as doctor
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model = setup[2]
    args = {"unitPrice":1500, "evidence":"每平1500"}
    model.side_effect = [
        decision(tool={"name":"inspect", "arguments":[
            {"name":"estimate", "arguments":args},
            {"name":"estimate", "arguments":{**args, "changes":{"dw":{"add":100}}}},
        ]}),
        decision(tool={"name":"deliver","outputs":[{"ref":"v1","format":"estimate"},
                                                    {"ref":"v2","format":"estimate"},{"ref":"v2","format":"dxf"}]}),
    ]
    logs = []
    assert asyncio.run(doctor.workbench_probe(logs.append)), logs
    assert model.await_count == 2
    assert [o["total"] for o in dialogue_context(model)["agent"]["observations"]] == [6480,6840]


def test_workbench_read_only_tool_does_not_save_or_change_order(preview, quotes, monkeypatch):
    send, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.side_effect = [
        decision(tool={"name":"estimate","arguments":{"unitPrice":1200,"evidence":"每平1200",
                                                       "changes":{"dh":{"add":200}}}}),
        decision(tool={"name":"deliver","outputs":[{"ref":"v1","format":"estimate"}]}),
    ]
    reply = send("direct-read", "加高200，按每平1200看看要多少钱，先不保存").json()["reply"]
    assert "方案试算" in reply and "5616" in reply and model.await_count == 2
    assert not quotes.get_all() and not render.called
    with wx.db() as con:
        original = json.loads(con.execute("SELECT content FROM drafts WHERE active=1").fetchone()[0])
        assert wx.review_order(original).form["dh"] == 2400
        assert not con.execute("SELECT * FROM agent_jobs").fetchall()


@pytest.mark.parametrize("bad", [
    {"tool":{"name":"inspect","calls":[{"kind":"order"}],"target":{"customer":"甲"}}},
    {"inspect":{"kind":"order","name":"estimate"}},
    {"inspect":[{"name":"estimate","arguments":{"kind":"order"}}]},
    {"inspect":[{"kind":"order","arguments":{},"target":{"customer":"甲"}}]},
    {"inspect":[{"kind":"order"},{"name":"revise"}]},
    {"inspect":[{"kind":"order"}],"outputs":[{"ref":"v1","format":"dxf"}]},
    {"inspect":[{"kind":"order"}],"tool":{"name":"price"}},
    {"tool":{"name":"estimate","kind":"draft"}},
    {"tool":{"name":"order"},"orderIntent":"update"},
    {"tool":{"name":["order"]}},
])
def test_workbench_read_adaptation_never_drops_conflicts(bad):
    with pytest.raises(door_intake.InvalidDecision):
        wx.brain.review_decision(json.dumps(bad), "甲", read_tools={"order", "estimate", "draft"})


def test_workbench_render_action_is_not_reinterpreted_as_a_read():
    decode = wx.brain.review_decision
    action = decode('{"tool":{"name":"render"}}', "出图", read_tools={"render"})
    assert action["tool"] == {"name":"render"} and "inspect" not in action
    read = decode('{"inspect":{"name":"render"}}', "查一下", read_tools={"render"})
    assert read["inspect"] == [{"kind":"render"}] and "tool" not in read


@pytest.mark.parametrize("raw, expected", [
    ({"tool":{"name":"lookup"},"lookup":["dw"]}, "lookup"),
    ({"tool":{"name":"quote_info"}}, "quote_info"),
    ({"tool":{"name":"intake"}}, "intake"),
    ({"orderIntent":"clarify"}, "orderIntent"),
])
def test_workbench_probe_records_a_wrong_valid_action_without_coaching(setup, monkeypatch, raw, expected):
    import asyncio
    import weixin_doctor as doctor
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model = setup[2]
    model.return_value = decision(**raw)
    logs = []
    assert not asyncio.run(doctor.workbench_probe(logs.append))
    assert model.await_count == 1 and expected in logs[-1] and "0 次试算" in logs[-1]


def test_workbench_unknown_tool_gets_only_safe_protocol_feedback(setup, monkeypatch):
    import asyncio
    import weixin_doctor as doctor
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model = setup[2]
    model.return_value = decision(tool={"name":"private-model-text","value":"private-amount"})
    logs = []
    assert not asyncio.run(doctor.workbench_probe(logs.append))
    assert model.await_count == 2 and "未注册" in logs[0]
    feedback = dialogue_context(model)["agent"]["observations"][-1]["error"]
    assert "inspect" in feedback and "kind" in feedback
    assert all(s not in feedback + str(logs) for s in ("private-", "6480", "6840", "1900", "360 元"))


def test_workbench_feedback_identifies_invalid_call_before_running_any_tool(setup, monkeypatch):
    import asyncio
    import weixin_doctor as doctor
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model = setup[2]
    preview = Mock(side_effect=AssertionError("partial execution"))
    monkeypatch.setattr(pricing, "preview", preview)
    model.return_value = decision(inspect=[
        {"kind":"estimate","unitPrice":1500,"evidence":"每平1500"},
        {"kind":"estimate","private-key":"private-value"},
    ])
    logs = []
    assert not asyncio.run(doctor.workbench_probe(logs.append))
    feedback = dialogue_context(model)["agent"]["observations"][-1]["error"]
    assert "第 2 项 estimate" in feedback and "unitPrice: missing" in feedback
    assert "未知字段" in feedback and "private-" not in feedback + str(logs)
    preview.assert_not_called()


@pytest.mark.parametrize("target,field", [
    ({"customer":"不应输出的名字"}, "customer"),
    ({"door":"单门"}, "door"),
    ({"previous":True}, "previous"),
    ({"day":"今天"}, "day"),
    ({"customer":"虚构测试客户","pick":2}, "pick"),
])
def test_workbench_probe_does_not_substitute_another_target(setup, monkeypatch, target, field):
    import asyncio
    import weixin_doctor as doctor
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    monkeypatch.setattr(wx.weixin_tasks, "catalog", Mock(side_effect=AssertionError("live catalog")))
    model = setup[2]
    model.return_value = decision(inspect=[{"kind":"draft","target":target}])
    logs = []
    assert not asyncio.run(doctor.workbench_probe(logs.append))
    assert field in logs[0] and "不应输出的名字" not in str(logs)
    assert model.await_count == 2 and "工具校验未通过" in logs[-1]


@pytest.mark.parametrize("error,reason", [
    (TimeoutError(), "超时"),
    (OSError("private"), "连接或读写失败"),
    (HTTPException(502,"模型服务返回 429：private"), "状态 429"),
])
def test_workbench_reports_the_failing_round(setup, monkeypatch, error, reason):
    import asyncio
    import weixin_doctor as doctor
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model = setup[2]
    model.side_effect = [decision(inspect=[{"kind":"order"}]), error]
    logs = []
    assert not asyncio.run(doctor.workbench_probe(logs.append))
    assert "第 2 轮" in logs[-1] and "对话模型" in logs[-1] and reason in logs[-1]
    assert "耗时" in logs[-1] and "private" not in str(logs)
    if isinstance(error, TimeoutError):
        assert "未收到响应头" in logs[-1]


def test_workbench_probe_recovers_from_wrong_subject_without_touching_erp(setup, monkeypatch):
    import asyncio
    import weixin_doctor as doctor
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    monkeypatch.setattr(wx.weixin_tasks, "catalog", Mock(side_effect=AssertionError("live catalog")))
    monkeypatch.setattr(wx, "db", Mock(side_effect=AssertionError("live database")))
    model = setup[2]
    trial = {"kind":"estimate","unitPrice":1500,"evidence":"每平1500"}
    model.side_effect = [
        decision(inspect=[{**trial,"target":{"previous":True}}]),
        decision(inspect=[trial, {**trial,"changes":{"dw":{"add":100}}}]),
        decision(tool={"name":"deliver","outputs":[{"ref":"v1","format":"estimate"},
                                                    {"ref":"v2","format":"estimate"},{"ref":"v2","format":"dxf"}]}),
    ]
    logs = []
    assert asyncio.run(doctor.workbench_probe(logs.append)), logs
    error, first, second = dialogue_context(model)["agent"]["observations"]
    assert "previous" in error["error"] and "360" not in error["error"]
    assert (first["ref"], second["ref"]) == ("v1", "v2")
    assert (first["total"], second["total"]) == (6480, 6840)
    assert "多步试算通过" in logs[-1]


def test_workbench_followups_use_remaining_time_without_extending_deadline(monkeypatch):
    fake = Mock()
    fake.monotonic.return_value = 100
    monkeypatch.setattr(wx.brain, "time", fake)
    assert wx.brain.decision_window(188) == 88
    fake.monotonic.return_value = 120
    assert wx.brain.decision_window(188) == 68
    fake.monotonic.return_value = 184
    assert wx.brain.decision_window(188) == 4
    fake.monotonic.return_value = 188
    with pytest.raises(TimeoutError):
        wx.brain.decision_window(188)


def test_workbench_slow_answer_is_not_discarded_or_replayed(monkeypatch):
    import asyncio
    clock = Mock()
    clock.monotonic.return_value = 100
    monkeypatch.setattr(wx.brain, "time", clock)
    windows = []

    async def wait(coro, timeout):
        windows.append(timeout)
        return await coro

    async def slow(context):
        clock.monotonic.return_value += 52
        return context

    monkeypatch.setattr(wx.brain, "asyncio", Mock(wait_for=wait, TimeoutError=asyncio.TimeoutError))
    ask = AsyncMock(side_effect=slow)
    assert asyncio.run(wx.brain.ask_model(ask, {"ok": True}, 188, 0)) == {"ok": True}
    ask.assert_awaited_once()
    assert windows == [88] and wx.brain.decision_window(188) == 36

    async def failed(context):
        clock.monotonic.return_value += 36
        raise TimeoutError

    ask = AsyncMock(side_effect=failed)
    with pytest.raises(TimeoutError):
        asyncio.run(wx.brain.ask_model(ask, {}, 188, 0))
    ask.assert_awaited_once()


def test_workbench_same_group_only_reuses_reviewed_base(preview, quotes, monkeypatch):
    send, _, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    review_order = Mock(wraps=wx.review_order)
    monkeypatch.setattr(wx, "review_order", review_order)
    trial = {"kind":"estimate", "unitPrice":1500, "evidence":"每平1500"}
    model.side_effect = [
        decision(inspect=[trial, {**trial, "changes":{"dw":{"add":100}}}]),
        decision(inspect=[{"kind":"draft", "changes":{"dh":{"add":50}}}]),
        decision(tool={"name":"deliver","outputs":[{"ref":"v1","format":"estimate"},
                                                    {"ref":"v2","format":"estimate"},{"ref":"v3","format":"summary"}]}),
    ]
    reply = send("group", "照旧和加宽100都按每平1500试算，另给加高50的参数").json()["reply"]
    assert "6480" in reply and "6840" in reply and "2450" in reply
    assert review_order.call_count == 2 and not quotes.get_all()


def test_weixin_peer_queues_are_independent_and_serial():
    import asyncio

    async def exercise():
        events = []
        first, other = "0"*64, "20" + "0"*62  # These used to collide in the same lock bucket.

        async def handle(peer):
            async with wx.peer_slot(peer):
                events.append(peer)

        async with wx.peer_slot(first):
            waiting = asyncio.create_task(handle(first))
            await asyncio.wait_for(handle(other), 1)
            assert events == [other] and not waiting.done()
        await waiting
        assert events == [other, first]
        assert first not in wx._peer_locks and other not in wx._peer_locks

    asyncio.run(exercise())


def test_brain_connection_reuse_is_limited_to_one_decision(monkeypatch):
    import asyncio
    import ai_routing
    import httpx

    clients = []
    real = httpx.AsyncClient

    def handle(request):
        assert "cookie" not in request.headers
        return httpx.Response(200, json={"ok": True}, headers={"Set-Cookie": "test=private; Path=/"})

    def create(**kwargs):
        client = real(transport=httpx.MockTransport(handle), **kwargs)
        clients.append(client)
        return client

    async def exercise():
        async def ask(key):
            return await ai_routing.request_model("https://example.invalid/chat", key, json={})

        async with ai_routing.model_session():
            for i in range(2):
                assert await wx.brain.ask_model(ask, "a", wx.time.monotonic()+10, i) == {"ok": True}
                assert ai_routing.model_header_ms() is not None
            assert len(clients) == 1 and not clients[0].is_closed
            await ask("b")
            assert len(clients) == 2
        async with ai_routing.model_session():
            assert ai_routing.model_header_ms() is None
            await ask("a")
        assert len(clients) == 3 and all(c.is_closed for c in clients)

    monkeypatch.setattr(httpx, "AsyncClient", create)
    asyncio.run(exercise())


def test_workbench_timeout_after_headers_does_not_retry_tools(setup, monkeypatch):
    import asyncio
    import ai_routing
    import httpx
    import weixin_doctor as doctor

    class InterruptedBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"choices":'
            raise TimeoutError

    attempts = []

    def handle(request):
        attempts.append(1)
        if len(attempts) == 1:
            return httpx.Response(200, json=decision(inspect=[{"kind":"order"}]))
        return httpx.Response(200, stream=InterruptedBody())

    real = httpx.AsyncClient
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(door_intake, "request_model", ai_routing.request_model)
    logs = []
    assert not asyncio.run(doctor.workbench_probe(logs.append))
    assert len(attempts) == 2 and "第 2 轮" in logs[-1] and "等待完整结果超时" in logs[-1], logs
    assert "choices" not in str(logs) and ai_routing.model_header_ms() is None


@pytest.mark.parametrize("fixed", [True, False])
def test_workbench_probe_omission_recheck_does_not_supply_answers(setup, monkeypatch, fixed):
    import asyncio
    import weixin_doctor as doctor
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model = setup[2]
    drawing = {"ref":"v1","format":"dxf"}
    quotes = [{"ref":key,"format":"estimate"} for key in ("v1","v2")]
    model.side_effect = [
        decision(inspect=[{"kind":"estimate","evidence":"每平1500","unitPrice":1500,"changes":{"dw":{"add":100}}},
                          {"kind":"estimate","evidence":"每平1500","unitPrice":1500}]),
        decision(tool={"name":"deliver","outputs":[drawing]}),
        decision(tool={"name":"deliver","outputs":[drawing] + (quotes if fixed else [])}),
    ]
    logs = []
    assert asyncio.run(doctor.workbench_probe(logs.append)) == fixed
    context = dialogue_context(model)["agent"]
    assert context["observations"][1]["difference"] == {"base":"v1","yuan":-360}
    feedback = context["observations"][-1]["error"]
    assert "交付复核" in feedback and "1900" not in feedback and "360" not in feedback
    assert "estimate" in context["availableOutputs"]["v1"]
    if not fixed:
        assert "未交付 1800 mm 试算" in "".join(logs)
        assert "未交付 1900 mm 试算" in "".join(logs)


@pytest.mark.parametrize("show_both", [True, False])
def test_workbench_live_recheck_preserves_intended_scope(preview, setup, quotes, monkeypatch, show_both):
    client, _, model, send = setup
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    drawing = {"ref":"v1","format":"dxf"}
    amounts = [{"ref":ref,"format":"estimate"} for ref in ("v2","v1")]
    model.side_effect = [
        decision(inspect=[{"kind":"estimate","unitPrice":1200,"evidence":"每平1200"},
                          {"kind":"estimate","unitPrice":1200,"evidence":"每平1200","changes":{"dh":{"add":200}}}]),
        decision(tool={"name":"dxf"}),
        decision(tool={"name":"deliver","outputs":[drawing] + (amounts if show_both else [])}),
    ]
    request = "原单和加高200两个都按每平1200算一下，多花超过300就发原版CAD，否则给高的。"
    request += "两份报价都发我" if show_both else "试算不要发给我，只发选中的图"
    reply = send("check-delivery", request).json()["reply"]
    assert reply.count("方案试算") == (2 if show_both else 0)
    assert reply.count("?wx=dxf-") == 1 and not quotes.get_all()
    assert "2400" in client.get(cad_path(reply) + "/details").json()["size"]
    assert dialogue_context(model)["agent"]["observations"][1]["difference"] == {"base":"v1","yuan":432}
    preview[1].assert_not_called()


def test_workbench_does_not_compare_different_customers(preview, setup, quotes, monkeypatch):
    _, _, model, send = setup
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.side_effect = [
        decision(inspect=[{"kind":"estimate","target":{"customer":name},"unitPrice":1300,"evidence":"每平1300"}
                          for name in ("张老板", "林虹")]),
        decision(tool={"name":"deliver","outputs":[{"ref":ref,"format":"estimate"} for ref in ("v1","v2")]}),
    ]
    reply = send("customers", "张老板和林虹按每平1300分别试算一下").json()["reply"]
    assert reply.count("方案试算") == 2 and "张老板" in reply and "林虹" in reply
    assert all("difference" not in item for item in dialogue_context(model)["agent"]["observations"])
    assert not quotes.get_all()


def test_doctor_retest_is_blind_and_separates_repairs(preview, monkeypatch, capsys):
    import asyncio
    import argparse
    import weixin_doctor as doctor
    import weixin_evaluation as evaluation
    _, render, side, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    selected = doctor.case_ids("004,010,017,020,4")
    assert selected == [4,10,17,20]
    for bad in ("0", "201", "1,,2", "1.2", "-3"):
        with pytest.raises(argparse.ArgumentTypeError):
            doctor.case_ids(bad)
    model.side_effect = [
        decision(tool={"name":"open","target":"测试乙"}),
        decision(tool={"name":"revise","sensitive-key":"secret-patch"}),
        decision(tool={"name":"revise"}),
        decision(tool={"name":"price","arguments":{"customer":"测试丙","unitPrice":"1650"}}),
        decision(steps=[{"text":"测试甲每平1650报价","tool":"price","customer":"测试甲","unitPrice":1650},
                        {"text":"测试乙线稿","tool":{"name":"sheet","target":"测试乙"}}]),
    ]
    assert asyncio.run(evaluation.evaluate(doctor.simulate, 0, None, selected=selected, repair=True))
    output = capsys.readouterr().out
    assert "首答通过 3/4" in output and "决策通过 4/4" in output and "010 原单变更提议 重答通过" in output
    assert "未知字段" in output and "extra_forbidden" in output
    assert model.await_count == 5
    assert not any(v in output + str(model.call_args_list) for v in ("secret-patch","sensitive-key","杭州张老板"))
    model.reset_mock()
    model.side_effect = [
        decision(tool={"name":"sheet", "target":{"customer":"测试乙"}}),
        decision(tool={"name":"price","unitPrice":1650,"target":{"customer":"不同客户"}}),
    ]
    assert not asyncio.run(evaluation.evaluate(doctor.simulate, 0, None, selected=[4,17], repair=True))
    assert model.await_count == 2 and "重答 0 条" in capsys.readouterr().out
    render.assert_not_called()
    side.assert_not_called()


def test_doctor_interruption_keeps_completed_cases_and_reports_remaining(preview, monkeypatch, capsys):
    import argparse
    import asyncio
    import weixin_doctor as doctor
    import weixin_evaluation as evaluation
    _, render, side, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    assert doctor.case_ids("45,116,123,146,158-200") == [45,116,123,146,*range(158,201)]
    assert doctor.case_ids("1,3-6,5-7") == [1,3,4,5,6,7]
    for bad in ("1-0", "22-21", "0-99", "200-201", "21-", "1-2-3"):
        with pytest.raises(argparse.ArgumentTypeError):
            doctor.case_ids(bad)
    model.side_effect = [
        decision(tool={"name":"price","unitPrice":1190}),
        TimeoutError(),
        decision(tool={"name":"open","target":{"previous":True}}),
    ]
    assert not asyncio.run(evaluation.evaluate(doctor.simulate, 0, None, selected=[123,158,159], repair=True))
    output = capsys.readouterr().out
    assert "已完成 2/3" in output and "决策通过 1/2" in output and "未通过编号：123" in output
    assert "预期 1900" in output and "1190" in output and "本地解析为 1900" in output
    assert "--cases 158 --repair" in output and model.await_count == 3
    model.reset_mock()
    model.side_effect = [TimeoutError(), OSError(), HTTPException(502, "模型服务返回 503：private")]
    assert not asyncio.run(evaluation.evaluate(doctor.simulate, 157, 43))
    output = capsys.readouterr().out
    assert "已完成 0/43" in output and "--cases 158-200" in output and model.await_count == 3
    assert "private" not in output and "决策通过" not in output
    model.reset_mock()
    model.side_effect = HTTPException(502, "模型服务返回 429：private")
    assert not asyncio.run(evaluation.evaluate(doctor.simulate, 0, None, selected=[1,3,4,5]))
    output = capsys.readouterr().out
    assert "429" in output and "private" not in output and "--cases 1,3-5" in output and model.await_count == 1
    render.assert_not_called()
    side.assert_not_called()


def test_doctor_uses_effective_filters_not_json_spelling():
    import weixin_evaluation as evaluation
    cases = list(evaluation.cases())
    tool = wx.weixin_agent.Tool
    assert cases[44].context["turns"] and "纯铜" in cases[44].context["turns"][0]["answer"]
    for query in ({"page":2}, {"page":2,"inherit":True,"view":"list"},
                  {"view":"list","status":["待初审"],"page":2}):
        assert evaluation.verify(cases[115], [tool(name="tasks", query=query)])
    for query in ({"page":2,"inherit":False}, {"page":2,"status":["待终审"]}, {"page":3}):
        assert not evaluation.verify(cases[115], [tool(name="tasks", query=query)])
    assert not evaluation.verify(cases[44], [tool(name="tasks")])
    diagnostics = []
    assert not evaluation.verify(cases[145], [tool(name="tasks", query={"view":"list","status":["待初审"]})],
                                 diagnostics.append)
    assert "view" in diagnostics[0] and "status" in diagnostics[0]
    previous = {"view":"list","status":["待绘制"],"start":"2026-01-01","customer":"测试甲"}
    result = wx.workspace.effective_query(wx.workspace.Query(page=2), previous, "翻页")
    assert result.page == 2 and result.status == ["待绘制"] and result.customer == "测试甲"
    assert result.start == "2026-01-01" and "page" not in previous
    with pytest.raises(wx.workspace.QueryError):
        wx.workspace.effective_query(wx.workspace.Query(page=2), None, "翻页")


def test_brain_call_layouts_bound_to_live_task_without_direct_write(preview, setup, quotes, monkeypatch):
    import main
    send, render, side, model = preview
    task = web_drawing(setup, "虚构新客户")
    bind_colleague(setup, monkeypatch)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.side_effect = [
        decision(tool="open", target={"customer":"新客户"}),
        decision(tool={"name":"price","parameters":{"target":"新客户","unitPrice":"1230"}}),
        decision(tool={"name":"revise", "patch":{"sm":"模型自行填写"}}),
        decision(tool={"name":"revise"}),
        decision(fields={"sm":{"value":"顶边打胶","quote":"顶边打胶"}}),
    ]
    assert "虚构新客户" in send("open-other", "同事录的新客户这单我想看一下", peer="b").json()["reply"]
    quote = send("rate-other", "新客户按每平1230给个价", peer="b").json()["reply"]
    assert "虚构新客户" in quote and "1230" in quote and "待确认" in quote
    preview_text = send("change-other", "车间批注留个顶边打胶", peer="b").json()["reply"]
    assert approval(preview_text) and "顶边打胶" in preview_text and "模型自行填写" not in preview_text
    assert model.await_count == 5 and not quotes.get_all()
    assert main.task_db.get_task(task["id"])["params"] == task["params"]
    render.assert_not_called()
    side.assert_not_called()


def test_brain_conflicting_parameters_and_partial_batch_never_execute(preview, setup, quotes, monkeypatch):
    send, render, side, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    conflicting = decision(tool={"name":"price","target":{"customer":"张老板"}},target={"customer":"林虹"},unitPrice=1600)
    model.side_effect = [conflicting, conflicting,
                         decision(steps=[{"text":"林虹每平1600报价","tool":{"name":"price","target":"林虹","unitPrice":1600}},
                                         {"text":"张老板出线稿","tool":{"name":"sheet","target":"张老板","args":{"target":"林虹"}}}]),
                         decision(tool={"name":"price","target":{"customer":"林虹"},"unitPrice":1600})]
    assert "未改订单" in send("conflict", "林虹每平1600报价").json()["reply"]
    assert "整组未执行" in send("partial", "林虹每平1600报价，张老板出线稿").json()["reply"]
    with wx.db() as con:
        assert not con.execute("SELECT 1 FROM agent_jobs").fetchone()
        assert not con.execute("SELECT 1 FROM quote_offers").fetchone()
    assert not quotes.get_all() and not render.called and not side.called


def test_brain_never_drops_unknown_or_conflicting_customer_fields():
    for data in [
        {"tool":"price","destination":{"customer":"测试乙"}},
        {"tool":{"name":"price","target":{"customer":"测试甲"}},"customer":"测试乙"},
        {"tool":{"name":"price","unitPrice":900},"args":{"unitPrice":1800}},
        {"tool":{"name":"quote_edit","op":"remove","target":"测试乙"}},
        {"tool":{"name":"quote_edit","op":"area","quantity":2,"edits":[{"op":"outerArea"}]}},
    ]:
        with pytest.raises(door_intake.InvalidDecision):
            wx.brain.adapt_call(data, "测试乙按每平1800算")


def test_workspace_synthetic_benchmark_coverage(preview, monkeypatch, capsys):
    import asyncio
    import weixin_doctor
    import weixin_evaluation as evaluation
    _, render, side, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    cases = list(evaluation.cases())
    assert len(cases) == len({c.text for c in cases}) == 200
    assert len({c.category for c in cases[:20]}) == 20
    assert all(not evaluation.verify(c, []) for c in cases)
    tool = wx.weixin_agent.Tool
    assert not evaluation.verify(cases[0], [tool(name="tasks", query={"customer":"其他人"})])
    assert not evaluation.verify(cases[2], [tool(name="price", unitPrice=1480, target={"customer":"其他人"})])
    assert not evaluation.verify(cases[2], [tool(name="price", unitPrice=1481)])
    assert not evaluation.verify(cases[2], [tool(name="price", unitPrice=1480),tool(name="revise")])
    assert not evaluation.verify(cases[11], [tool(name="quote_edit", edits=[
        {"op":"regroup", "sources":[1,3], "items":[{"label":"打包", "price":250, "unit":"套", "quantity":1}]}])])
    responses = []
    for case in cases:
        if len(case.expected) > 1:
            responses.append(decision(steps=[{"text":fragment, "tool":t}
                                             for fragment, t in zip(case.text.split("，"), case.expected)]))
            continue
        expected = dict(case.expected[0])
        if expected["name"] == "chat":
            expected["answer"] = "哑光更柔和。"
        if expected["name"] == "clarify":
            expected["answer"] = "单价是多少？"
        if case.category == "合并明细":
            expected["edits"] = [{"op":"regroup","sources":[2,3],
                                  "items":[{"label":"打包", "price":250, "unit":"套", "quantity":1}]}]
        responses.append(decision(tool=expected))
    model.side_effect = responses
    assert asyncio.run(evaluation.evaluate(weixin_doctor.simulate, 0, 200))
    assert "200/200" in capsys.readouterr().out
    assert model.await_count == 200 and "杭州张老板" not in str(model.call_args_list)
    render.assert_not_called()
    side.assert_not_called()


def test_workspace_partial_search_from_inspection_returns_choices(preview, setup, monkeypatch):
    send, render, side, model = preview
    first = web_drawing(setup, "台州甲客户", 1700)
    second = web_drawing(setup, "温州甲客户", 2100)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.return_value = decision(inspect=[{"kind":"order","keys":["dw"],"target":{"customer":"甲客户"}}])
    reply = send("inspect-which", "甲客户那张到底多宽").json()["reply"]
    assert first["id"] in reply and second["id"] in reply and "请选序号" in reply
    assert model.await_count == 1
    model.return_value = decision(tool={"name":"price","target":{"pick":2},"unitPrice":1500})
    priced = send("price-pick", "第二个按每平1500报价").json()["reply"]
    assert "待确认" in priced and "1500" in priced and reply.split("2. ERP #")[1].split()[1] in priced
    assert first["id"] not in str(model.call_args_list) and second["id"] not in str(model.call_args_list)
    render.assert_not_called()
    side.assert_not_called()


def test_workspace_alignment_preserves_source_and_rejects_injected_or_omitted_text():
    steps = [{"text":"测试甲,按每平1500报价", "tool":{"name":"price","unitPrice":1500,"target":{"customer":"测试甲"}}},
             {"text":"测试乙出线稿","tool":{"name":"sheet","target":{"customer":"测试乙"}}}]
    text = "测试甲，按每平 1500 报价，测试乙出线稿"
    assert wx.brain.parts(text, steps)[0].text == "测试甲，按每平 1500 报价"
    for altered in (text.replace("1500","1500.8"), text.replace("出线稿","不要出线稿"), text + "并改原单"):
        with pytest.raises(ValueError):
            wx.brain.parts(altered, steps)


def test_workspace_shared_dates_without_private_history(preview, setup, monkeypatch):
    from datetime import timedelta
    import main
    send, render, side, model = preview
    day = (wx.workspace.today() - timedelta(days=1)).isoformat()
    task = web_drawing(setup)
    main.task_db.update_task(task["id"], {"created_at":day + "T00:12:00+08:00", "status":"待初审"})
    bind_colleague(setup, monkeypatch)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    tool_reply(model, "tasks", query={"view":"count", "status":["待初审"], "start":day, "end":day})
    assert "共 1 单" in send("count", "昨天收进来等初审的几单", peer="b").json()["reply"]
    tool_reply(model, "tasks", query={"inherit":True, "view":"list"})
    reply = send("which", "分别是谁的", peer="b").json()["reply"]
    assert "台州林虹" in reply and "杭州张老板" not in reply and "私人备注" not in reply
    model.return_value = decision(tool={"name":"lookup", "target":{"pick":1}}, lookup=["dh"])
    reply = send("pick", "第一单多高", peer="b").json()["reply"]
    assert "2980" in reply
    assert dialogue_context(model)["agent"]["lastTasks"]["selectable"] == 1
    for value in ("台州林虹", task["id"], "私人备注", "raw-only", "杭州张老板"):
        assert value not in str(model.call_args_list)
    tool_reply(model, "open", target={"customer":"林虹", "day":"昨天"})
    assert "台州林虹" in send("exact", "昨天林虹那单给我核一下", peer="b").json()["reply"]
    render.assert_not_called()
    side.assert_not_called()


def test_workspace_fuzzy_suggest_never_open_and_select_bound_snapshot(preview, setup, monkeypatch):
    import main
    send, render, side, model = preview
    task = web_drawing(setup)
    bind_colleague(setup, monkeypatch)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "sheet", target={"customer":"林红"})
    reply = send("similar", "林红线稿看一下").json()["reply"]
    assert "相近候选" in reply and "台州林虹" in reply and "未切换" in reply
    tool_reply(model, "open", target={"pick":1})
    assert "过期" in send("foreign", "第一单", peer="b").json()["reply"]
    assert "上次列表" not in send("own", "第一个").json()["reply"]
    assert "台州林虹" in send("own", "第一个").json()["reply"]
    main.task_db.update_task(task["id"], {"status":"待修改"})
    assert "已修改或删除" in send("changed", "第一单").json()["reply"]
    tool_reply(model, "tasks", query={"view":"list","customer":"林虹"})
    send("again", "重新查林虹所有的单子")
    main.task_db.delete_task(task["id"])
    tool_reply(model, "sheet", target={"pick":1})
    assert "已修改或删除" in send("gone", "第一个出线稿").json()["reply"]
    send("clear-last", "清空对话记忆")
    assert "过期" in send("expired", "第一份出线稿").json()["reply"]
    assert "lastTasks" not in dialogue_context(model)["agent"]
    render.assert_not_called()
    side.assert_not_called()


def test_workspace_suspended_price_and_multi_action(preview, setup, quotes, monkeypatch):
    send, render, side, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "price")
    assert "每平方米" in send("ask", "这单怎么算价").json()["reply"]
    tool_reply(model, "tasks")
    overview = send("interrupt", "咱车间任务进度如何").json()["reply"]
    assert "今日新增" in overview and "共 2 单" in overview
    tool_reply(model, "tasks", query={"view":"list","inherit":True})
    assert "共 2 单" in send("show-tasks", "具体都有谁").json()["reply"]
    assert "还是刚才报价" in send("uncertain", "2").json()["reply"]
    tool_reply(model, "price", unitPrice=1480)
    reply = send("rate", "1480").json()["reply"]
    assert "1480" in reply and "杭州张老板" in reply and "待确认" in reply
    model.return_value = decision(steps=[
        {"text":"张老板按每平1500报价", "tool":{"name":"price", "unitPrice":1500, "target":{"customer":"张老板"}}},
        {"text":"林虹的线稿", "tool":{"name":"sheet", "target":{"customer":"林虹"}}},
        {"text":"还没画的多少", "tool":{"name":"tasks","query":{"view":"count","status":["待绘制"]}}},
    ])
    reply = send("multi", "张老板按每平1500报价，林虹的线稿，还没画的多少").json()["reply"]
    assert "确认报价" in reply and "取线稿" in reply and "待绘制 · 共 2 单" in reply
    assert not quotes.get_all()
    render.assert_not_called()
    side.assert_not_called()


def test_workflow_doctor_only_uses_synthetic_decisions(preview, setup, quotes, monkeypatch):
    import asyncio
    import weixin_doctor
    _, render, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.reset_mock()
    model.side_effect = [decision(tool=t) for t in (
        {"name":"unfinished"}, {"name":"resume", "target":{"day":"昨天"}}, {"name":"review"},
        {"name":"review", "query":{"status":["待修改"]}, "prepare":["sheet"]},
        {"name":"review", "prepare":["price","sheet"], "unitPrice":1500})]
    monkeypatch.setattr(wx, "db", Mock(side_effect=AssertionError("must not access real orders")))
    assert asyncio.run(weixin_doctor.workflow_scenarios())
    assert dialogue_context(model)["agent"]["unfinished"]["count"] == 2
    assert model.await_count == 5 and not quotes.get_all() and not render.called
    assert not setup[0].app.state.render_weixin_sheet.called


def test_work_resume_yesterday_recalculates_and_never_replays_approval(preview, setup, quotes, monkeypatch):
    send, _, _, model = preview
    task = web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "price", target={"customer":"林虹"}, unitPrice=1500)
    assert "8046 元" in send("rate", "林虹每平1500报价").json()["reply"]
    tool_reply(model, "quote_edit", edits=[{"op":"add", "label":"上楼费", "unit":"套", "price":300}])
    assert "8346 元" in send("added", "上楼费也算上，300一套").json()["reply"]
    with wx.db() as con:
        prior = con.execute("SELECT request_key FROM quote_offers").fetchone()[0]
        con.execute("UPDATE agent_work SET updated=updated-86400")
        con.execute("UPDATE agent_turns SET created=0")
    send("switch", "切换到杭州张老板")
    assert not send("old", "确认报价").headers.get("x-door-quote")
    tool_reply(model, "resume", target={"day":"昨天"})
    reply = send("continue", "昨天没报完那个接着做").json()["reply"]
    assert "台州林虹" in reply and "续办" in reply and "上楼费" in reply and "8346 元" in reply, reply
    assert "台州林虹" not in json.dumps(dialogue_context(model), ensure_ascii=False)
    assert not quotes.get_all()
    with wx.db() as con:
        assert con.execute("SELECT request_key FROM quote_offers").fetchone()[0] != prior
    assert send("yes", "确认报价").headers["x-door-quote"] == "1"
    assert quotes.get_by_id(1)["doorGroups"][0]["taskId"] == task["id"]
    assert not send("yes", "确认报价").headers.get("x-door-quote")
    assert len(quotes.get_all()) == 1
    tool_reply(model, "unfinished")
    assert "没有可续办" in send("list", "还有哪些报价没有完成").json()["reply"]


@pytest.mark.parametrize("change_rate", [False, True])
def test_work_resume_edit_without_extra_round_trip(preview, setup, quotes, monkeypatch, change_rate):
    send, _, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "price", target={"customer":"林虹"}, unitPrice=1500)
    send("rate", "林虹每平1500报价")
    tool_reply(model, "quote_edit", edits=[{"op":"add", "label":"上楼费", "unit":"套", "price":300}])
    send("added", "上楼费也算上，300一套")
    send("switch", "切换到杭州张老板")
    with wx.db() as con:
        con.execute("UPDATE agent_turns SET created=0")
    send("back", "切换到林虹")
    assert not send("expired", "确认报价").headers.get("x-door-quote")
    if change_rate:
        tool_reply(model, "price", unitPrice=1000)
        reply = send("change", "门体每平1000再报一次").json()["reply"]
        assert "5664 元" in reply and "上楼费" in reply and "续办上次" in reply, reply
    else:
        tool_reply(model, "quote_edit", edits=[{"op":"set", "target":"上楼费", "price":500}])
        reply = send("change", "上楼费这项要五百").json()["reply"]
        assert "8546 元" in reply and "接续上次" in reply, reply
    assert not quotes.get_all()
    assert dialogue_context(model)["quote"]["rows"][-1][1] == "上楼费"
    assert send("approve", "确认报价").headers["x-door-quote"] == "1"


@pytest.mark.parametrize("change_other", [False, True])
def test_work_batch_correction_preserves_every_other_step(numbered_quote, quotes, monkeypatch, change_other):
    send, model = numbered_quote
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    edits = [{"op":"add","label":"上楼","price":320}, {"op":"add","label":"保洁","price":50}]
    def batch(items, task):
        return decision(steps=[{"text":"漏了两项，上楼320，保洁50", "tool":{"name":"quote_edit","edits":items}},
                               {"text":"再出线稿", "tool":{"name":task}}])
    model.side_effect = [batch(edits[:1], "sheet"), batch(edits, "open" if change_other else "sheet")]
    reply = send("mixed", "漏了两项，上楼320，保洁50，再出线稿").json()["reply"]
    assert dialogue_context(model)["agent"]["observations"][-1]["step"] == 1
    with wx.db() as con:
        count = con.execute("SELECT COUNT(*) FROM agent_jobs").fetchone()[0]
    if change_other:
        assert "整组未执行" in reply and not count, reply
    else:
        assert "9130 元" in reply and "取线稿" in reply and count == 2, reply
    assert not quotes.get_all()


def test_work_resume_interrupted_rate_and_ambiguous_memory(preview, setup, quotes, monkeypatch):
    send, _, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    for customer in ("杭州张老板", "林虹"):
        tool_reply(model, "price", target={"customer":customer})
        assert "每平方米" in send(customer, customer + "报价").json()["reply"]
    tool_reply(model, "resume")
    reply = send("which", "接着办刚刚没算完的").json()["reply"]
    assert "杭州张老板" in reply and "台州林虹" in reply and "哪位" in reply
    assert dialogue_context(model)["agent"]["unfinished"]["count"] == 2
    reply = send("return", "切换到杭州张老板").json()["reply"]
    assert "每平方米" in reply, reply
    model.reset_mock()
    reply = send("rate", "1480").json()["reply"]
    assert "杭州张老板" in reply and "1480" in reply and "台州林虹" not in reply
    model.assert_not_called()
    assert not quotes.get_all()


@pytest.mark.parametrize("reason", ["delete", "edit", "clear", "cancel", "expire", "other"])
def test_work_resume_is_private_and_invalidated(preview, setup, quotes, monkeypatch, reason):
    import main
    send, _, _, model = preview
    task = web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "price", target={"customer":"林虹"}, unitPrice=1638)
    assert "1638" in send("price", "林虹每平1638报价").json()["reply"]
    peer = "a"
    if reason == "delete":
        main.delete_task(task["id"], setup[1])
    elif reason == "edit":
        main.task_db.update_task(task["id"], {"params":{**task["params"], "dw":1999}})
    elif reason == "expire":
        with wx.db() as con:
            con.execute("UPDATE agent_work SET updated=0")
    elif reason == "other":
        bind_colleague(setup, monkeypatch)
        peer = "b"
    else:
        send("stop", "清空对话记忆" if reason == "clear" else "取消报价")
    tool_reply(model, "resume")
    reply = send("continue", "那张没有做完的报价接着来", peer=peer).json()["reply"]
    assert "没有找到对应" in reply and "1638" not in reply, reply
    assert not quotes.get_all()


def test_review_query_gates_bad_orders_then_prepares_each_output(preview, setup, quotes, monkeypatch):
    import main
    send, render, _, model = preview
    good = web_drawing(setup)
    bad = web_drawing(setup, "钱国军")
    main.task_db.update_task(bad["id"], {"params":{**bad["params"], "lock_core_height":3200}})
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "review", query={"project":"东区大门"}, prepare=["price","sheet"], unitPrice=1500)
    text = "东区大门的单子先检查，没问题的出线稿、每平1500算报价"
    reply = send("audit", text).json()["reply"]
    assert "锁芯高度" in reply and "钱国军" in reply and "8046 元" in reply, reply
    sheet, price = re.findall(r"「([^」]+ \d{6})」", reply)
    assert not quotes.get_all() and not render.called and not setup[0].app.state.render_weixin_sheet.called
    assert send("audit", text).json()["reply"] == reply
    assert send("approve", price).headers["x-door-quote"] == "1"
    assert quotes.get_by_id(1)["doorGroups"][0]["taskId"] == good["id"]
    assert send("sheet", sheet).content == b"jpg"
    assert setup[0].app.state.render_weixin_sheet.call_args.args[0]["dhdw"] == "台州林虹"
    assert "杭州张老板" in send("still", "查看草稿").json()["reply"]


def test_review_repeat_checks_web_quote_before_saving(preview, setup, quotes, monkeypatch):
    import main
    send, _, _, model = preview
    task = web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "review", target={"customer":"林虹"}, prepare=["price"], unitPrice=1500)
    reply = send("inspect", "林虹那张先查一遍，过关的话每平1500报价").json()["reply"]
    command, = re.findall(r"「(确认报价 \d{6})」", reply)
    main.task_db.update_task(task["id"], {"quote_status":"已报价"})
    assert "未重复保存" in send("stale", command).json()["reply"]
    assert "失效" in send("again", command).json()["reply"]
    assert not quotes.get_all()


def test_review_never_approves_fuzzy_results_or_guessed_rates(preview, setup, quotes, monkeypatch):
    send, _, _, model = preview
    web_drawing(setup)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "review", query={"customer":"台州林红"}, prepare=["sheet"])
    reply = send("wrong", "核查台州林红的全部订单，没问题就画图").json()["reply"]
    assert "共 0 单" in reply and "林虹" not in reply, reply
    tool_reply(model, "review", query={}, prepare=["sheet"])
    assert "取线稿" not in send("too-broad", "只检查林虹的，没问题再出线稿").json()["reply"]
    tool_reply(model, "review", prepare=["price"], unitPrice=1800)
    assert "确认报价" not in send("wrong-number", "检查下1800宽那张，没问题再报价").json()["reply"]
    with wx.db() as con:
        assert not con.execute("SELECT 1 FROM agent_jobs").fetchone()


def test_review_pricing_warnings_do_not_change_charges(preview, setup, quotes, monkeypatch):
    import main
    send, _, _, model = preview
    task = web_drawing(setup)
    main.task_db.update_task(task["id"], {"params":{**task["params"], "fingerprint_lock":"智能锁AF-88"}})
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    tool_reply(model, "price", target={"customer":"林虹"}, unitPrice=1500)
    reply = send("price", "林虹每平1500报价").json()["reply"]
    assert "智能锁AF-88" in reply and "已含价" in reply and "8046 元" in reply, reply
    tool_reply(model, "review", prepare=["sheet", "price"])
    reply = send("check", "你帮忙检查一下，没问题再出图报价").json()["reply"]
    assert "已含价" in reply and "取线稿" not in reply, reply
    assert not quotes.get_all()
    group = {"doorQuantity":2, "items":[{"productName":"拉手 + 智能锁AF-88", "unitPrice":1680},
                                       {"productName":"智能锁af-88", "unitPrice":680}]}
    warnings = pricing.audit_items({"sl":"1樘", "fingerprint_lock":"智能锁AF-88"}, group)
    assert len(warnings) == 2 and "重复计费" in warnings[1] and "数量不同" in warnings[0]


def test_workspace_group_filter_horizon_and_page(preview, setup, monkeypatch):
    import main
    send, _, _, model = preview
    task = web_drawing(setup)
    main.task_db.update_task(task["id"], {"created_at":"2025-12-31T16:01:00Z", "approved_at":"2026-02-01",
                                         "params":dict(task["params"], dhrq="2026.02.20"), "status":"已通过"})
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    for field, expected in (("created","2026-01-01"), ("due","2026-02-20"), ("approved","2026-02-01")):
        tool_reply(model, "tasks", query={"view":"group","groupBy":"customer","dateField":field,
                                          "start":expected,"end":expected, "status":["已通过"]})
        assert "台州林虹：1 单" in send(field, f"按客户汇总{expected}的已通过任务").json()["reply"]
    tool_reply(model, "tasks", query={"view":"list", "customer":"林虹"})
    send("list", "查林虹")
    with wx.db() as con:
        con.execute("UPDATE agent_results SET expires=0")
    tool_reply(model, "open", target={"pick":1})
    assert "过期" in send("ttl", "看看第一单").json()["reply"]
    with wx.db() as con:
        items = {str(i):dict(task, id=str(i)) for i in range(12)}
        monkeypatch.setattr(wx.weixin_tasks, "catalog", lambda: items)
        q = wx.workspace.Query(view="list")
        page = wx.workspace.run(con, "test", q, "")
        assert len(page.picks) == 8
        wx.workspace.save(con, "test", page)
        page2 = wx.workspace.run(con, "test", wx.workspace.Query(inherit=True, page=2), "")
        assert len(page2.picks) == 4 and not set(r[0] for r in page.picks) & set(r[0] for r in page2.picks)
        with pytest.raises(wx.workspace.QueryError):
            wx.workspace.run(con, "test", wx.workspace.Query(start="2026-02-29"), "")
        with pytest.raises(wx.workspace.QueryError):
            wx.workspace.run(con, "test", wx.workspace.Query(customer="虚构"), "统计下单量")


def test_workspace_repair_after_three_distinct_reads(preview, monkeypatch):
    send, _, _, model = preview
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.side_effect = [
        decision(inspect=[{"kind":"order","keys":["dw"]}]),
        decision(inspect=[{"kind":"order","keys":["dh"]}]),
        decision(inspect=[{"kind":"order","keys":["ys"]}]),
        decision(tool={"name":"tasks","query":{"start":"bad-date"}}),
        decision(tool={"name":"tasks","query":{"view":"count"}}),
    ]
    assert "共 1 单" in send("repair-many", "帮我核对资料，再看看一共几单").json()["reply"]
    observations = dialogue_context(model)["agent"]["observations"]
    assert len(observations) == 4 and "日期" in observations[-1]["error"]


def test_shared_erp_select_render_and_quote_read_only(preview, setup, quotes):
    import main
    send, render, side, model = preview
    task = web_drawing(setup)
    task_id = task["id"]
    main.task_db.update_task(task_id, {"status": "待初审"})
    before = main.task_db.get_task(task_id)
    model.reset_mock()
    listing = send("list", "ERP绘图任务").json()["reply"]
    assert task_id in listing and "台州林虹" in listing and "待初审" in listing
    info = send("open", "查一下台州林虹的订单").json()["reply"]
    assert "台州林虹" in info and "2980" in info and "ERP" in info, info
    assert "私人备注" not in info and "raw-only" not in info
    assert len(setup[0].get(PATH + "/drafts").json()["items"]) == 1
    sheet = send("sheet", f"ERP #{task_id} 生成线稿")
    assert sheet.headers["x-door-task"] == task_id
    assert setup[0].app.state.render_weixin_sheet.call_args.args[0]["customCadDetail"] == "raw-only"
    assert "台州林虹" in send("effect", "生成效果图").json()["reply"]
    assert send("approve", "确认").content.startswith(b"\xff\xd8")
    assert side.call_args.args[0]["customCadDetail"] == "raw-only"
    render.assert_called_once()
    assert "10046 元" in send("price", "台州林虹的" + BUNDLE).json()["reply"]
    assert send("save", "确认报价").content == b"quote-jpeg"
    assert quotes.get_by_id(1)["doorGroups"][0]["taskId"] == task_id
    model.assert_not_awaited()
    answer(model, "宽改1900", dw=1900)
    assert "未修改" in send("edit", "宽改1900").json()["reply"]
    assert main.task_db.get_task(task_id) == before and len(main.task_db.load_all_tasks()) == 2


def test_erp_task_updated_then_deleted_invalidates_approvals(preview, setup, quotes):
    import main
    send, render, *_ = preview
    task = web_drawing(setup)
    assert "10046 元" in send("quote", "台州林虹的" + BUNDLE).json()["reply"]
    main.task_db.update_task(task["id"], {"params": dict(task["params"], dw=2000)})
    assert "没有有效" in send("stale", "确认报价").json()["reply"]
    assert "2000" in send("read", "查看草稿").json()["reply"]
    assert not quotes.get_all()
    send("render", "生成效果图")
    main.delete_task(task["id"], setup[1])
    assert "ERP 删除" in send("confirm", "确认").json()["reply"]
    render.assert_not_called()
    assert "未找到" in send("missing-erp", "ERP 台州林虹").json()["reply"]


def test_shared_erp_disambiguation_and_direct_access(preview, setup, quotes):
    send, *_ = preview
    first = web_drawing(setup)
    second = web_drawing(setup, width=2000)
    for query in ("ERP 东区大门", "ERP WX-081", "台州林虹的" + BUNDLE):
        reply = send(query, query).json()["reply"]
        assert first["id"] in reply and second["id"] in reply and "多份" in reply, reply
    assert "杭州张老板" in send("current", "查看草稿").json()["reply"]
    assert "10046 元" in send("choose", "#" + first["id"] + " 试算").json()["reply"]
    assert not quotes.get_all()


def test_erp_lookup_ai_customer_and_follow_after_web_edit(preview, setup):
    import main
    send, _, _, model = preview
    task = web_drawing(setup)
    payload = {"fields": {}, "questions": [], "lookup": ["dh"],
               "tool": {"name": "lookup", "target": {"customer": "台州林虹"}}}
    model.return_value = {"choices": [{"message": {"content": json.dumps(payload)}}]}
    reply = send("height", "台州林虹那张门有多高").json()["reply"]
    assert "2980" in reply and task["id"] in reply and "2400" not in reply
    send("back", "切换到杭州张老板")
    task_id = send("line", "生成线稿").headers["x-door-task"]
    current = main.task_db.get_task(task_id)
    main.task_db.update_task(task_id, {"params": dict(current["params"], dh=2500)})
    assert "2500" in send("refresh", "查看草稿").json()["reply"]
    assert send("line-again", "生成线稿").headers["x-door-task"] == task_id
    assert setup[0].app.state.render_weixin_sheet.call_args.args[0]["dh"] == 2500


def bind_colleague(setup, monkeypatch):
    client, user, _, send = setup
    users = wx.user_db.load_all_users()
    users["B"] = {"name": "销售乙", "role": "录入员"}
    monkeypatch.setattr(wx.user_db, "load_all_users", lambda: users)
    user.update(uid="B", name="销售乙")
    assert "已绑定" in send("bind-b", client.post(PATH + "/code").json()["command"], peer="b").json()["reply"]


def test_auto_shared_without_print_and_live_edit(preview, setup, quotes, monkeypatch):
    import main
    send, render, _, model = preview
    add_single_door(send, model, "台州林虹")
    task, other = main.task_db.load_all_tasks()
    assert task["customer"] == "台州林虹" and not task["ref_text"]
    assert task["status"] == "待绘制" and other["customer"] == "杭州张老板"
    bind_colleague(setup, monkeypatch)
    for command in ("最近订单", "查看最近订单", "帮我查一下最近的订单"):
        listing = send(command, command, peer="b").json()["reply"]
        assert task["id"] in listing and listing.count("台州林虹") == 1
    assert "台州林虹" not in send("own", "最近草稿", peer="b").json()["reply"]
    assert "3000 元" in send("offer", "给台州林虹报价 单价1500", peer="b").json()["reply"]
    answer(model, "宽改成1100", dw=1100)
    proposal = send("change", "宽改成1100").json()["reply"]
    assert task["id"] in proposal and main.task_db.get_task(task["id"]) == task
    assert "修改记录已保存" in send("approve-change", approval(proposal)).json()["reply"]
    assert "没有有效" in send("stale", "确认报价", peer="b").json()["reply"]
    assert "1100" in send("live", "查看台州林虹的信息", peer="b").json()["reply"]
    assert not quotes.get_all()
    assert len(main.task_db.load_all_tasks()) == 2 and main.task_db.get_task(task["id"])["params"]["dw"] == 1100
    render.assert_not_called()
    setup[0].app.state.render_weixin_sheet.assert_not_called()


def test_explicit_revision_is_private_preview_with_audit(preview, setup, monkeypatch):
    import main
    send, _, _, model = preview
    task, = main.task_db.load_all_tasks()
    bind_colleague(setup, monkeypatch)
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    text = "把杭州张老板这单宽改成1900，给车间留个话：门内侧预留两处走线孔"
    model.side_effect = [
        decision(tool={"name": "revise", "target": {"customer": "杭州张老板"}}),
        decision(fields={"dw": {"value": 1900, "quote": "宽改成1900"},
                         "sm": {"value": "门内侧预留两处走线孔", "quote": "门内侧预留两处走线孔"}})]
    reply = send("suggest", text, peer="b").json()["reply"]
    command = approval(reply)
    assert "1800 → 1900" in reply and "车间生产批注" in reply
    assert "未修改" in send("wrong", command, peer="a").json()["reply"]
    assert "未修改" in send("plain", "确认", peer="b").json()["reply"]
    assert "未修改" in send("quoted", command, peer="b", quoted=True).json()["reply"]
    assert send("preview", "预览修改稿", peer="b").content == b"jpg"
    form = setup[0].app.state.render_weixin_sheet.call_args.args[0]
    assert form["dw"] == 1900 and form["sm"] == "门内侧预留两处走线孔"
    assert main.task_db.load_all_tasks() == [task]
    saved = send("accept", command, peer="b").json()["reply"]
    assert "修改记录已保存" in saved
    assert send("accept", command, peer="b").json()["reply"] == saved
    assert "未修改" in send("repeat", command, peer="b").json()["reply"]
    updated, = main.task_db.load_all_tasks()
    assert updated["params"] == form and updated["weixin_account"] == task["weixin_account"]
    log, = updated["history"]
    assert "微信" in log["modified_by"] and "销售乙（B）" in log["modified_by"] and log["modified_at"]
    assert {"field":"dw", "label":"门框总宽", "old":"1800", "new":"1900"} in log["changes"]
    assert {"field":"sm", "label":"车间生产批注", "old":"", "new":"门内侧预留两处走线孔"} in log["changes"]
    assert "门内侧预留两处走线孔" in send("check", "查看草稿").json()["reply"]


@pytest.mark.parametrize("reason", ["cancel", "time", "switch", "web", "role", "delete"])
def test_revision_cannot_survive_context_change(preview, setup, monkeypatch, reason):
    import main
    send, _, _, model = preview
    task, = main.task_db.load_all_tasks()
    answer(model, "总宽加到1990", dw=1990)
    command = approval(send("suggest", "总宽加到1990").json()["reply"])
    if reason == "time":
        with wx.db() as con:
            con.execute("UPDATE order_revisions SET expires=0")
    elif reason == "web":
        main.task_db.update_task(task["id"], {"params": {**task["params"], "dh": 2410}})
    elif reason == "delete":
        main.task_db.delete_task(task["id"])
    elif reason == "role":
        monkeypatch.setattr(wx.user_db, "load_all_users", lambda: {"A": {"role": "初审员"}})
    else:
        send("leave", "新单" if reason == "switch" else "取消修改")
    before = main.task_db.load_all_tasks()
    response = send("confirm", command)
    assert response.status_code == 403 if reason == "role" else "未修改" in response.json()["reply"]
    assert main.task_db.load_all_tasks() == before


def test_workshop_notes_and_revised_offer(preview, monkeypatch):
    import main
    send, _, _, model = preview
    text = "内包套80，内左右压框0上压框0，内套工字形，批注：下口留槽"
    answer(model, text, sm="下口留槽", has_inner=True, trim_back_in=80, trim_style_inner="工字形包套",
           overlap_back_lr=0, overlap_back_top=0)
    first = send("first-edit", text).json()["reply"]
    original = approval(first)
    assert "80/80/0/0mm" in first, first
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    model.side_effect = [decision(tool={"name":"revise"}),
                         decision(fields={"sm":{"value":"内侧打胶", "quote":"内侧打胶", "mode":"append"}})]
    second = send("second-edit", "批注再加一条：内侧打胶").json()["reply"]
    assert "下口留槽\n内侧打胶" in second, second
    assert "未修改" in send("wrong", original).json()["reply"]
    assert "修改记录已保存" in send("right", approval(second)).json()["reply"]
    task, = main.task_db.load_all_tasks()
    assert task["params"]["sm"] == "下口留槽\n内侧打胶"
    assert "80/80/0/0mm" in send("after", "查看草稿").json()["reply"]


def test_revision_rechecks_under_task_lock(preview, setup):
    import main
    send, _, _, model = preview
    task, = main.task_db.load_all_tasks()
    answer(model, "总宽改到1960", dw=1960)
    cmd = approval(send("request", "总宽改到1960").json()["reply"])
    def interleave(*args):
        main.task_db.update_task(task["id"], {"confirm_status": "已确认"})
        main._confirm_weixin_revision(*args)
    setup[0].app.state.confirm_weixin_revision = interleave
    assert "未修改" in send("accept", cmd).json()["reply"]
    current = main.task_db.get_task(task["id"])
    assert current["params"] == task["params"] and not current["history"]


def test_workshop_notes_only_ask_once_and_keep_manual_width(setup):
    client, _, model, send = setup
    send("bind", client.post(PATH + "/code").json()["command"])
    answer(model, "上海张老板", dhdw="上海张老板")
    assert "车间生产批注（可跳过）" in send("cust", "上海张老板").json()["reply"]
    answer(model, "车间预留插销孔", sm="预留插销孔")
    assert "车间生产批注（可跳过）" not in send("note", "车间预留插销孔").json()["reply"]
    assert "车间生产批注（手填）：预留插销孔" in send("check", "查看草稿").json()["reply"]
    reviewed = wx.review([{"key": k, "value": v} for k, v in dict(
        has_outer=True, sel_hys="可拆卸合页", sel_nk="外开", overlap_front_top=20).items()], [])
    assert reviewed.form["overlap_front_top"] == 20 and reviewed.form["overlap_front_lr"] == 10


def test_chat_dialogue_does_not_write_order_or_leak(preview, setup, quotes, monkeypatch):
    import main
    send, render, _, model = preview
    client = setup[0]
    before = main.task_db.load_all_tasks()
    private = client.get(PATH + "/drafts").json()["items"]
    tool_reply(model, "chat", answer="竖向拉丝会拉长视觉比例，乱纹则更容易掩盖细小划痕。")
    assert "掩盖" in send("ask", "拉丝铜和乱纹铜怎么选？").json()["reply"]
    tool_reply(model, "chat", answer="那就优先看乱纹铜的小样。")
    assert "小样" in send("follow", "那我更在意耐看呢").json()["reply"]
    context = json.loads(json.loads(model.call_args.kwargs["json"]["messages"][1]["content"])["context"])
    assert "dialogue" not in context and "划痕" not in str(context)
    tool_reply(model, "chat", answer="已保存报价单，已生成效果图。")
    assert "已保存" not in send("false-success", "进度呢").json()["reply"]
    assert client.get(PATH + "/drafts").json()["items"] == private and main.task_db.load_all_tasks() == before
    tool_reply(model, "chat", answer="建议实际比对色样。")
    send("again", "选哪个色号好看")
    bind_colleague(setup, monkeypatch)
    send("other", "为什么呢", peer="b")
    assert "dialogue" not in model.call_args.kwargs["json"]["messages"][1]["content"]
    assert not client.get(PATH + "/drafts").json()["items"]
    assert not quotes.get_all()
    render.assert_not_called()


def test_direct_ai_sends_only_explicit_question_never_dispatches_output(preview, setup, quotes):
    import main
    send, render, _, model = preview
    before = main.task_db.load_all_tasks()
    assert "确认" in send("offer", "生成效果图").json()["reply"]
    model.reset_mock()
    model.return_value = {"choices": [{"message": {"content": "确认生成效果图"}}]}
    question = "拉丝铜配哪种拉手？"
    reply = send("chat", "AI：" + question).json()["reply"]
    assert "只读" in reply
    payload = model.call_args.kwargs["json"]
    assert "response_format" not in payload and "tools" not in payload
    assert payload["messages"][1:] == [{"role": "user", "content": question}]
    assert "杭州张老板" not in str(payload) and "2400" not in str(payload)
    assert send("chat", "AI：" + question).json()["reply"] == reply
    model.assert_awaited_once()
    assert main.task_db.load_all_tasks() == before and not quotes.get_all()
    render.assert_not_called()


def test_missing_model_target_uses_literal_erp_customer_not_active(preview, setup, quotes):
    send, render, _, model = preview
    task = web_drawing(setup, "钱国军")
    web_drawing(setup, "台州林虹", width=2000)
    tool_reply(model, "price", unitPrice=1500)
    offer = send("rate", "钱国军那张门按1500重新算一下").json()["reply"]
    assert task["id"] in offer and "8046 元" in offer and "杭州张老板" not in offer
    assert "未操作" in send("ambiguous", "台州林虹和钱国军按1500重新算").json()["reply"]
    model.return_value = {"choices": [{"message": {"content": json.dumps(
        {"fields": {}, "questions": [], "drawing": "effect"})}}]}
    reply = send("draw", "想看看台州林虹那扇门做出来的样子").json()["reply"]
    assert "台州林虹" in reply and "2000" in reply and "钱国军" not in reply
    render.assert_not_called()
    assert not quotes.get_all()


def test_switch_customers_mid_draft_and_back(preview, setup, quotes):
    send, _, _, model = preview
    add_single_door(send, model, "王老板")
    answer(model, "陈先生，宽1234", dhdw="陈先生", dw=1234)
    send("unfinished", "新单：陈先生，宽1234")
    tool_reply(model, "price", target={"customer": "王老板"}, unitPrice=1500)
    offer = send("other", "陈先生这单先放放，王老板那个按1500重新算一下").json()["reply"]
    assert "3000 元" in offer and "王老板" in offer, offer
    image = send("third", "杭州张老板单子的效果图").json()["reply"]
    assert "杭州张老板" in image and "需渲染" in image, image
    assert "没有有效" in send("stale", "确认报价").json()["reply"]
    restored = send("resume", "切换到陈先生").json()["reply"]
    assert "1234" in restored and "请补充" in restored
    assert not quotes.get_all()


@pytest.mark.parametrize("with_price", [True, False])
def test_pair_quote_and_effect_have_separate_targets_and_approvals(preview, setup, quotes, with_price):
    import main
    send, render, side, model = preview
    price_task = web_drawing(setup, "台州林虹")
    art_task = web_drawing(setup, "钱国军", 2200)
    tool_reply(model, "quote_and_render", target={"customer": "台州林虹"}, other={"customer": "钱国军"},
               **({"unitPrice": 1500} if with_price else {}))
    text = "给钱国军出张效果图，台州林虹单价1500元/平报价" if with_price else "报台州林虹单子的报价，钱国军单子的效果图"
    reply = send("two", text).json()["reply"]
    assert "台州林虹" in reply and "钱国军" in reply and "2200" in reply and "确认生成效果图" in reply, reply
    assert "分别" in send("which", "确认").json()["reply"]
    render.assert_not_called()
    assert not quotes.get_all()
    if not with_price:
        assert "每平" in reply
        reply = send("rate", "1500元/平").json()["reply"]
    assert "8046 元" in reply
    assert send("save", "确认报价").headers["x-door-quote"] == "1"
    assert quotes.get_by_id(1)["doorGroups"][0]["taskId"] == price_task["id"]
    render.assert_not_called()
    assert send("draw", "确认生成效果图").content.startswith(b"\xff\xd8")
    assert side.call_args.args[0]["dhdw"] == "钱国军"
    render.assert_called_once()
    assert "分别" in send("which", "确认").json()["reply"]
    assert "没有有效" in send("again", "确认生成效果图").json()["reply"]
    render.assert_called_once()
    assert main.task_db.get_task(art_task["id"]) == art_task


def test_pair_fails_closed_on_swapped_targets_and_deleted_drawings(preview, setup, quotes):
    import main
    send, render, _, model = preview
    web_drawing(setup, "台州林虹")
    art = web_drawing(setup, "钱国军")
    text = "给台州林虹报价每平1500，再给钱国军出张效果图"
    tool_reply(model, "quote_and_render", target={"customer": "钱国军"}, other={"customer": "台州林虹"})
    assert "未出图" in send("swapped", text).json()["reply"]
    tool_reply(model, "price", target={"customer": "台州林虹"}, unitPrice=1500)
    assert "未出图" in send("lost", text).json()["reply"]
    assert "杭州张老板" in send("same", "查看草稿").json()["reply"]
    tool_reply(model, "quote_and_render", target={"customer": "台州林虹"}, other={"customer": "钱国军"})
    assert "确认生成效果图" in send("both", text).json()["reply"]
    main.delete_task(art["id"], setup[1])
    assert "未调用" in send("deleted", "确认生成效果图").json()["reply"]
    assert not quotes.get_all()
    render.assert_not_called()


def test_colleague_can_only_find_published_order(legacy_preview, setup, quotes, monkeypatch):
    import main
    send, render, _, model = legacy_preview
    with monkeypatch.context() as patch:
        patch.setattr(wx, "sync_drawing", lambda *args: None)
        add_single_door(send, model, "台州林虹")
    bind_colleague(setup, monkeypatch)
    model.reset_mock()
    assert "未找到" in send("private", "查看台州林虹的订单", peer="b").json()["reply"]
    assert "没有当前草稿" in send("empty", "同步到ERP", peer="b").json()["reply"]
    assert not main.task_db.load_all_tasks()
    shared = send("share", "同步到 ERP").json()["reply"]
    task, = main.task_db.load_all_tasks()
    assert task["id"] in shared and "同事可发" in shared and "已同步" in shared, shared
    assert "未重复" in send("share-again", "同步到ERP").json()["reply"]
    info = send("read-b", "查看客户台州林虹的订单信息", peer="b").json()["reply"]
    assert task["id"] in info and "2120" in info and "?wx=" not in info
    assert "未重复" in send("share-b", "同步到ERP", peer="b").json()["reply"]
    assert "3000 元" in send("rate-b", "帮我给台州林虹报价，单价1500元/平", peer="b").json()["reply"]
    assert not quotes.get_all() and main.task_db.load_all_tasks() == [task]
    model.assert_not_awaited()
    render.assert_not_called()
    setup[0].app.state.render_weixin_sheet.assert_not_called()


def test_incomplete_draft_stays_private_on_sync(preview):
    import main
    send, _, _, model = preview
    original, = main.task_db.load_all_tasks()
    answer(model, "李老板", dhdw="李老板")
    send("new", "新单：李老板")
    reply = send("sync", "同步到ERP").json()["reply"]
    assert "尚未同步" in reply and "门型" in reply
    assert main.task_db.load_all_tasks() == [original]


def test_colleague_conflicting_partial_draft_requires_selection(preview, setup, quotes, monkeypatch):
    send, _, _, model = preview
    task = web_drawing(setup)
    bind_colleague(setup, monkeypatch)
    answer(model, "台州林虹，门宽900", dhdw="台州林虹", dw=900)
    send("partial", "台州林虹，门宽900", peer="b")
    model.reset_mock()
    reply = send("ask", "生成台州林虹的报价！", peer="b").json()["reply"]
    assert "多份" in reply and task["id"] in reply and "900" in reply
    assert "900" in send("still", "查看草稿", peer="b").json()["reply"]
    selected = send("choose", f"ERP #{task['id']} 报价 单价1500", peer="b").json()["reply"]
    assert "8046 元" in selected and "确认报价" in selected, selected
    assert not quotes.get_all()
    model.assert_not_awaited()


@pytest.mark.parametrize("unfinished", [False, True])
def test_colleague_quote_by_name_first_message(preview, setup, quotes, monkeypatch, unfinished):
    import main
    send, _, _, model = preview
    add_single_door(send, model, "台州林虹")
    task_id = send("line-a", "生成线稿").headers["x-door-task"]
    send("offer-a", "单价1200元/平")
    assert send("save-a", "确认报价").headers["x-door-quote"] == "1"
    before = main.task_db.get_task(task_id)
    bind_colleague(setup, monkeypatch)
    if unfinished:
        answer(model, "台州林虹", dhdw="台州林虹")
        assert "请补充" in send("draft-b", "台州林虹", peer="b").json()["reply"]
    tool_reply(model, "quote_image", target={"customer": "台州林虹"})
    model.reset_mock()
    for mid in ("first", "repeat"):
        reply = send(mid, "生成台州林虹的报价！", peer="b").json()["reply"]
        assert "台州林虹" in reply and "870" in reply and "2120" in reply and "每平" in reply, reply
        assert not any(s in reply for s in ("最近订单", "未找到", "1200 元", "2400 元"))
    assert "3000 元" in send("rate-b", "1500元/平", peer="b").json()["reply"]
    assert send("save-b", "确认报价", peer="b").headers["x-door-quote"] == "2"
    assert send("again-b", "查看台州林虹的报价单", peer="b").headers["x-door-quote"] == "2"
    assert quotes.get_by_id(2)["doorGroups"][0]["taskId"] == task_id
    assert main.task_db.get_task(task_id) == before
    assert len(setup[0].get(PATH + "/drafts").json()["items"]) == int(unfinished)
    model.assert_not_awaited()


@pytest.mark.parametrize("first", ["查看台州林虹的信息", "生成台州林虹的线稿图", "生成台州林虹的效果图"])
def test_colleague_named_drawing_first_message(preview, setup, monkeypatch, first):
    import main
    send, render, _, model = preview
    add_single_door(send, model, "台州林虹")
    task_id = send("line-a", "生成线稿").headers["x-door-task"]
    before = main.task_db.get_task(task_id)
    bind_colleague(setup, monkeypatch)
    model.reset_mock()
    result = send("first", first, peer="b")
    if "线稿" in first:
        assert result.headers["x-door-task"] == task_id
    elif "效果图" in first:
        assert "台州林虹" in result.json()["reply"] and "确认" in result.json()["reply"]
        render.assert_not_called()
        assert send("approve-b", "确认", peer="b").content.startswith(b"\xff\xd8")
        render.assert_called_once()
    else:
        assert task_id in result.json()["reply"] and "2120" in result.json()["reply"]
    assert "2120" in send("again", "查一下台州林虹的订单", peer="b").json()["reply"]
    assert not setup[0].get(PATH + "/drafts").json()["items"]
    assert main.task_db.get_task(task_id) == before
    model.assert_not_awaited()


def test_colleague_quote_ai_and_multiple_drawings(preview, setup, quotes, monkeypatch):
    send, _, _, model = preview
    first = web_drawing(setup)
    bind_colleague(setup, monkeypatch)
    tool_reply(model, "quote_image", target={"customer": "台州林虹"})
    reply = send("ai", "台州林虹那份价格表发我一下", peer="b").json()["reply"]
    assert first["id"] in reply and "每平" in reply, reply
    setup[1].update(uid="A", name="测试销售")
    second = web_drawing(setup, width=2000)
    for mid, text in (("named", "生成台州林虹的报价！"), ("ai-again", "把台州林虹的价格表发给我")):
        reply = send(mid, text, peer="b").json()["reply"]
        assert first["id"] in reply and second["id"] in reply and "多份" in reply, reply
    assert not quotes.get_all()


def test_shared_erp_cannot_read_colleague_draft_or_offer(preview, setup, quotes, monkeypatch):
    client, user, _, send = setup
    task_id = send("sheet", "生成线稿").headers["x-door-task"]
    send("price", "单价1200元/平")
    send("save", "确认报价")
    private_id = client.get(PATH + "/drafts").json()["items"][0]["id"]
    bind_colleague(setup, monkeypatch)
    reply = send("find", "ERP #" + task_id, peer="b").json()["reply"]
    assert "杭州张老板" in reply and private_id not in reply and "2400" in reply
    assert not client.get(PATH + "/drafts").json()["items"]
    assert client.get(PATH + "/drafts/" + private_id).status_code == 404
    assert "没有可直接取回" in send("other-offer", "查看报价单", peer="b").json()["reply"]
    assert len(quotes.get_all()) == 1
    send("colleague-price", "单价1800元/平", peer="b")
    assert send("colleague-save", "确认报价", peer="b").content == b"quote-jpeg"
    assert send("colleague-view", "查看报价单", peer="b").headers["x-door-quote"] == "2"
    assert pricing.linked_quote(task_id, "杭州张老板")["id"] == 1


def test_shared_and_private_view_same_task_no_duplicate(preview, setup, quotes):
    import main
    send, *_ = preview
    task_id = send("sheet", "生成线稿").headers["x-door-task"]
    before = main.task_db.get_task(task_id)
    shown = send("find", "查看ERP里面杭州张老板的订单").json()["reply"]
    assert task_id in shown and "读取 ERP 原单" in shown
    assert send("list", "最近订单").json()["reply"].count("杭州张老板") == 1
    assert "需渲染正面" in send("request", f"ERP #{task_id} 生成正面效果图订单").json()["reply"]
    assert "6480 元" in send("rate", "杭州张老板报价单价1500").json()["reply"]
    assert send("ok", "确认报价").content == b"quote-jpeg"
    assert main.task_db.get_task(task_id) == before
    main.delete_task(task_id, setup[1])
    assert not setup[0].get(PATH + "/drafts").json()["items"]
    assert "杭州张老板" not in send("after", "最近订单").json()["reply"]
    assert quotes.get_by_id(1)["customerName"] == "杭州张老板"


def test_wx_bundle_named_voice_after_drawing_and_switch(preview, quotes, monkeypatch):
    send, render, _, model = preview
    text = "台州林虹，对开门1800×2980，右外开，3号色"
    answer(model, text, dhdw="台州林虹", door_type="对开门", dw=1800, dh=2980, sl="1", product_name="不锈钢镀铜门",
           sel_kx="右开", sel_nk="外开", has_outer=False, has_inner=False, mshd=80, ys="3号色",
           zmks="平板", fmks="平板", zmls="标配", fmls="标配", st_val="标准锁体",
           sel_hys="三维可调合页", fingerprint_lock="无")
    assert "必填项已齐" in send("lin", "新单：" + text).json()["reply"]
    task_id = send("line", "生成线稿").headers["x-door-task"]
    monkeypatch.setattr(pricing.accessory_db, "get_all", lambda: [
        {"id": 1, "name": "三维可调合页 对开", "unit": "套", "unitPrice": 80, "category": "合页"}])
    model.reset_mock()
    info = send("bundle", "台州林虹的" + BUNDLE).json()["reply"]
    assert "台州林虹" in info and "10046 元" in info and "确认报价" in info, info
    assert "铝胶滑盖拉手和安智杰指纹锁" in info and "1 套 × 2000 元/套" in info and "合页" not in info
    assert not quotes.get_all()
    assert send("save-bundle", "确认报价").headers["x-door-quote"] == "1"
    group, = quotes.get_by_id(1)["doorGroups"]
    assert group["taskId"] == task_id and [r["unitPrice"] for r in group["items"]] == [1500, 2000]
    send("other", "切换到杭州张老板")
    again = send("changed", "给台州林虹" + BUNDLE.replace("2000", "1800")).json()["reply"]
    assert "台州林虹" in again and "9846 元" in again and "杭州" not in again
    assert "9746 元" in send("reprice", "第2项单价改为1700元").json()["reply"]
    assert len(quotes.get_all()) == 1
    model.assert_not_awaited()
    render.assert_not_called()


def test_wx_bundle_ambiguous_customer_and_price(preview, quotes):
    send, _, _, model = preview
    add_single_door(send, model, "台州林虹")
    add_single_door(send, model, "台州林虹", width=900)
    reply = send("ambiguous", "台州林虹的" + BUNDLE).json()["reply"]
    assert "多份" in reply and "870" in reply and "900" in reply
    assert "#编号 试算" in reply
    target = next(line.split()[0] for line in reply.splitlines() if "870×2120" in line)
    assert "870 × 2120" in send("choose", target + " 试算").json()["reply"]
    unknown = send("unknown", "苏州李女士的" + BUNDLE).json()["reply"]
    assert "未找到" in unknown and "按当前单试算" in unknown and "2000 元/套" in unknown
    assert "5000 元" in send("current", "按当前单试算").json()["reply"]
    assert "没有可继续" in send("repeat-choice", "按当前单试算").json()["reply"]
    send("pending", "单价1200元/平")
    unclear = send("unclear", BUNDLE.replace("按2000", "分别按2000")).json()["reply"]
    assert "分别" in unclear and "合计" in unclear
    assert "未核对" in send("stale", "确认报价").json()["reply"]
    assert not quotes.get_all()


def test_wx_bundle_voice_prefix_separate_rows_and_scope(preview, quotes):
    send, _, _, model = preview
    model.reset_mock()
    reply = send("rates", "[语音] 请帮我给张老板这单，门体每平方米1500元，拉手每套800，指纹锁1200元/套，其余都不报。").json()["reply"]
    assert "报价合计：8480 元" in reply and "02　拉手" in reply and "03　指纹锁" in reply, reply
    assert send("save", "确认报价").content == b"quote-jpeg"
    assert [r["unitPrice"] for r in quotes.get_by_id(1)["doorGroups"][0]["items"]] == [1500, 800, 1200]
    door_only = send("just", "只报门体1500元/㎡").json()["reply"]
    assert "6480 元" in door_only and "拉手" not in door_only and "指纹锁" not in door_only
    model.assert_not_awaited()


def test_wx_bundle_no_replay_after_switch_expiry_or_confirmation(preview, quotes):
    send, _, _, model = preview
    add_single_door(send, model)
    for step in ("switch", "expire", "confirm"):
        assert "未找到" in send("miss-"+step, "错名字的" + BUNDLE).json()["reply"]
        if step == "switch":
            send("switch", "切换到杭州张老板")
        elif step == "expire":
            with wx.db() as con:
                con.execute("UPDATE quote_choices SET expires=0")
        else:
            assert "没有有效" in send("confirm", "确认报价").json()["reply"]
        assert "没有可继续" in send("again-"+step, "按当前单试算").json()["reply"]
    assert not quotes.get_all()


def test_wx_bundle_ai_resolves_previous_without_inventing_prices(preview, quotes):
    send, _, _, model = preview
    add_single_door(send, model)
    model.reset_mock()
    tool_reply(model, "quote_items", target={"previous": True}, itemNames=["铝胶滑盖拉手和安智杰指纹锁"])
    info = send("ai", "上一单的" + BUNDLE).json()["reply"]
    model.assert_awaited_once()
    assert "杭州张老板" in info and "8480 元" in info, info
    tool_reply(model, "quote_items", target={"previous": True}, itemNames=["指纹锁"])
    wrong = send("bad", "上一单的" + BUNDLE).json()["reply"]
    assert "确认报价" not in wrong and "原报价未改动" in wrong
    assert not quotes.get_all()


@pytest.mark.parametrize("value", ["20000000元一套", "2000.005元一套", "2套2000元一套", "2000元一套，另收运费300"])
def test_wx_bundle_no_partial_amounts(value):
    parsed = wx.weixin_quote_edit.specified_quote(BUNDLE.replace("2000元一套", value))
    assert not parsed or parsed.question


@pytest.fixture
def numbered_quote(preview, quotes):
    send, _, _, model = preview
    assert "6480 元" in send("rate", "门体每平1500元").json()["reply"]
    reply = send("extras", "新增指纹锁680元/套，新增铝雕滑盖拉手1000元/套，新增拉手600元/付").json()["reply"]
    assert "04　拉手" in reply and "8760 元" in reply, reply
    model.reset_mock()
    return send, model


@pytest.mark.parametrize(("saved", "answer", "amount"), [
    (False, "02", "9160"), (True, "是第3项", "8840"), (False, "是指纹锁", "9160"), (True, "滑盖拉手那个", "8840")])
def test_wx_revision_numbered_clarification(numbered_quote, quotes, saved, answer, amount):
    send, model = numbered_quote
    if saved:
        assert send("save", "确认报价").headers["x-door-quote"] == "1"
    text = "04拉手去掉 06价格改为1680/套"
    reply = send("edit", text).json()["reply"]
    assert "04 拉手" in reply and "去掉" in reply and "没有找到 06" in reply and "1680 元/套" in reply, reply
    assert "02 指纹锁" in reply and "03 铝雕滑盖拉手" in reply and "01 门体" not in reply
    assert "04拉手去掉06" not in reply and "安装费" not in reply
    assert "还未核对" in send("premature", "确认报价").json()["reply"]
    assert "不是可选项" in send("bad-unit", "01").json()["reply"]
    assert "不是可选项" in send("deleted", "04").json()["reply"]
    revised = send("answer", answer).json()["reply"]
    assert amount + " 元" in revised and "04　拉手" not in revised and "1680 元/套" in revised, revised
    assert send("answer", answer).json()["reply"] == revised
    assert len(quotes.get_all()) == int(saved)
    assert send("confirmed", "确认报价").headers["x-door-quote"] == str(1 + saved)
    items = quotes.get_by_id(1 + saved)["doorGroups"][0]["items"]
    assert [r["unitPrice"] for r in items] == ([1500, 680, 1680] if amount == "8840" else [1500, 1680, 1000])
    if saved:
        assert len(quotes.get_by_id(1)["doorGroups"][0]["items"]) == 4
    model.assert_not_awaited()


@pytest.mark.parametrize("text", ["04拉手去掉03价格改为1680/套", "去掉04拉手 03价格改为1680/套",
                                 "03单价改为1680元/套，再把04拉手去掉", "04 拉手 去掉 03 价格 改为 1680/套"])
def test_wx_revision_numbered_edits_without_followup(numbered_quote, quotes, text):
    send, model = numbered_quote
    reply = send("edit", text).json()["reply"]
    assert "8840 元" in reply and "04　拉手" not in reply and "铝雕滑盖拉手" in reply, reply
    assert not quotes.get_all()
    model.assert_not_awaited()


def test_wx_revision_six_rows_resolve_before_delete(numbered_quote, quotes):
    send, model = numbered_quote
    send("more", "增加安装费100元，新增合页200元/套")
    reply = send("edit", "04拉手去掉 06价格改为1680/套").json()["reply"]
    assert "04　安装费" in reply and "05　合页" in reply and "9940 元" in reply, reply
    assert "1680 元/套" in reply and "06　" not in reply and not quotes.get_all()
    assert not wx.weixin_quote_edit.direct("04拉手不要去掉 06价格改为1680/套")
    model.assert_not_awaited()


def test_wx_revision_mismatched_name_cancel_and_switch(numbered_quote, quotes):
    send, model = numbered_quote
    reply = send("wrong", "02拉手去掉 03价格改为1680/套").json()["reply"]
    assert "不符" in reply and "报价合计" not in reply, reply
    assert "取消" in send("cancel", "取消").json()["reply"]
    with wx.db() as con:
        assert not con.execute("SELECT * FROM quote_questions").fetchall()
    send("again", "单价1500/平方")
    send("extra", "新增指纹锁680元/套，新增拉手600元/付")
    assert "没有找到 06" in send("question", "03拉手去掉 06改为1680元/套").json()["reply"]
    add_single_door(send, model)
    with wx.db() as con:
        assert not con.execute("SELECT * FROM quote_questions").fetchall()
    assert "3000 元" in send("other", "单价1500/平方").json()["reply"]
    assert not quotes.get_all()


@pytest.mark.parametrize("layout", ["array", "single", "flat"])
def test_quote_regroup_pasted_detail_and_split(preview, quotes, monkeypatch, layout):
    send, _, _, model = preview
    send("rate", "单价1500/平方")
    monkeypatch.delenv("WEIXIN_AGENT_MODE")
    lock, handle = "安志杰AF-12", "铝雕滑盖拉手150*300"
    package = handle + "+" + lock
    tool_reply(model, "quote_edit", edits=[{"op":"add", "label":name, "unit":"套", "price":price}
                                          for name, price in [(lock,680),(handle,1999),("墙厚超宽",1000)]])
    before = send("items", f"加{lock} 680元/套，{handle} 1999元/套，墙厚超宽 1000元/套").json()["reply"]
    assert "04　墙厚超宽" in before, before
    text = (f"02　{lock}\n1 套 × 680 元/套 = 680 元\n03　{handle}\n"
            f"1 套 × 1999 元/套 = 1999 元 改成一项 {package} 1 套 × 1680 元/套 = 1680 元")
    edit = {"op":"regroup", "sources":[2,3],
            "items":[{"label":package,"unit":"套","price":1680,"quantity":1}]}
    tool_reply(model, "quote_edit", **{"array":{"edits":[edit]}, "single":{"edits":edit}, "flat":edit}[layout])
    reply = send("regroup", text).json()["reply"]
    assert "02　" + package in reply and "03　墙厚超宽" in reply and "04　" not in reply, reply
    assert "1 套 × 1680 元/套 = 1680 元" in reply and "报价合计：9160 元" in reply
    assert not quotes.get_all()
    assert send("accept", "确认报价").headers["x-door-quote"] == "1"
    tool_reply(model, "quote_edit", edits=[{"op":"regroup", "sources":[2],
               "items":[{"label":"拉手","unit":"套","price":1200},{"label":"锁具","unit":"套","price":480}]}])
    reply = send("split", "02拆成两项，拉手1200元/套，锁具480元/套").json()["reply"]
    assert "02　拉手" in reply and "03　锁具" in reply and "04　墙厚超宽" in reply, reply
    assert quotes.get_by_id(1)["doorGroups"][0]["items"][1]["productName"] == package


@pytest.mark.parametrize("source,price,total", [
    ([2, 2],680,1680), ([1, 3],680,1680), ([2, 3],660,1680), ([2, 3],680,1600),
])
def test_regroup_never_drops_stale_prices_or_other_rows(source, price, total):
    rows = [{"productName":"门体","pricingRole":"mainDoor"},
            {"productName":"锁具","quantity":1,"unit":"套","unitPrice":680},
            {"productName":"拉手","quantity":1,"unit":"套","unitPrice":1999}]
    text = (f"02 锁具\n1套×{price}元/套={price}元\n03 拉手\n1套×1999元/套=1999元\n"
            f"合一项 锁具+拉手 1套×1680元/套={total}元")
    edit = pricing.Edit(op="regroup", sources=source, items=[{"label":"锁具+拉手","price":1680,"unit":"套"}])
    with pytest.raises(pricing.NeedDetail):
        pricing.resolve_edits(pricing.Revision(text, [edit], semantic=True), rows)


def test_regroup_spoken_row_numbers_inherit_verified_names_and_unit():
    rows = [{"productName":"门体","pricingRole":"mainDoor"},
            {"productName":"锁具","quantity":1,"unit":"套","unitPrice":680},
            {"productName":"拉手","quantity":1,"unit":"套","unitPrice":1999}]
    group = {"items":rows}
    edit = pricing.Edit(op="regroup", sources=[2,3], items=[{"price":1380,"unit":"套"}])
    change = pricing.Revision("第二项和第三项合一项，算1380元", [edit], semantic=True)
    pricing.apply_changes({"doorGroups":[group]}, pricing.resolve_edits(change, rows))
    assert [r["productName"] for r in group["items"]] == ["门体", "锁具+拉手"]
    assert group["items"][1]["unitPrice"] == 1380


def test_wx_revision_multiple_edits_follow_up_and_version(preview, quotes, monkeypatch):
    send, render, _, model = preview
    send("line", "生成线稿")
    monkeypatch.setattr(pricing.accessory_db, "get_all", lambda: [
        {"id": 1, "name": "三维可调合页 对开", "unit": "套", "unitPrice": 80, "category": "合页"}])
    send("price", "报价，单价1000/平方")
    guide = send("how", "修改单樘明细").json()["reply"]
    assert "合页" in guide and "第2项" in guide
    assert "还未核对" in send("premature", "确认报价").json()["reply"]
    change = send("edit", "单樘明细里合页单价改成100，数量改为2套，再加安装费300元").json()["reply"]
    assert "2 套 × 100 元" in change and "安装费" in change and "4820 元" in change
    assert not quotes.get_all()
    assert send("save", "确认报价").headers["x-door-quote"] == "1"
    assert "4520 元" in send("remove", "去掉第3项").json()["reply"]
    changed = send("multiple", "门体单价改为1200，订购数量改为2樘").json()["reply"]
    assert "安装费" not in changed and "10768 元" in changed
    assert send("again", "确认报价").headers["x-door-quote"] == "2"
    assert send("retry", "确认报价").headers["x-door-quote"] == "2"
    assert len(quotes.get_by_id(1)["doorGroups"][0]["items"]) == 3
    assert len(quotes.get_by_id(2)["doorGroups"][0]["items"]) == 2
    assert "1 樘" in send("fields", "查看草稿").json()["reply"]
    assert model.await_count == 2
    render.assert_not_called()


def test_wx_revision_uses_web_pricing_modes_without_changing_cad(preview, quotes):
    send, _, _, model = preview
    text = "外包套160工字形，内包套60斜包套"
    answer(model, text, has_outer=True, trim_front_in=160, trim_style_outer="工字形",
           has_inner=True, trim_back_in=60, trim_style_inner="斜包套")
    confirm_change(send, "trim", text)
    send("price", "单价1000/平方")
    changed = send("frame", "改按门框面积，门套另算每平500").json()["reply"]
    assert "门体（门框面积）" in changed and "外包套" in changed and "内包套" in changed and "× 500 元" in changed
    assert "内门套（另计）" in send("outer", "按外围面积计价").json()["reply"]
    changed = send("size", "计价尺寸改成1800×2300").json()["reply"]
    assert "门框尺寸：1800 × 2400" in changed and "计价尺寸：1800 × 2300" in changed
    changed = send("area", "门体计价面积按4.5平方").json()["reply"]
    assert "4.5000 ㎡ × 1000 元" in changed and "按指定面积" in changed
    assert send("ok", "确认报价").content == b"quote-jpeg"
    door = quotes.get_by_id(1)["doorGroups"][0]["items"][0]
    assert door["height"] == 2300 and door["quantity"] == 4.5
    assert "2400" in send("check", "查看草稿").json()["reply"]


def test_wx_revision_model_and_invalid_numbers(preview, quotes):
    send, _, _, model = preview
    send("rate", "单价1000/平方")
    send("extra", "增加运费200元")
    tool_reply(model, "quote_edit", edits=[{"op":"set", "target":"运费", "price":120}])
    revised = send("update", "运费这块就收120块吧，其它照旧").json()["reply"]
    assert "4440 元" in revised
    context = json.loads(model.call_args.kwargs["json"]["messages"][1]["content"])["context"]
    assert json.loads(context)["quote"]["rows"][1][1] == "运费"
    tool_reply(model, "quote_edit", edits=[{"op":"set", "target":"运费", "price":999}])
    assert "没有核对" in send("wrong", "运费这块就收300块").json()["reply"]
    assert "还未核对" in send("no", "确认报价").json()["reply"]
    assert "没有找到" in send("bad", "第2项单价改为300，删除第9项").json()["reply"]
    assert "4440 元" in send("recover", "第2项数量改为1项").json()["reply"]
    assert not quotes.get_all()


def test_wx_revision_chinese_rows_and_ambiguous_match(preview, quotes):
    send, _, _, _ = preview
    send("rate", "单价1000/平方")
    assert "4520 元" in send("extra", "增加外拉手200元/套").json()["reply"]
    assert "4720 元" in send("qty", "第二项改成两套").json()["reply"]
    assert "4820 元" in send("more", "新增内拉手100元/套").json()["reply"]
    assert "匹配多项" in send("ambiguous", "拉手单价改成150").json()["reply"]
    assert "还未核对" in send("stale", "确认报价").json()["reply"]
    assert "4720 元" in send("remove", "第三项去掉").json()["reply"]
    assert "5152 元" in send("repriced", "单价1100/平方").json()["reply"]
    changed = send("compound", "外拉手算两套，每套120元，另加安装费300元").json()["reply"]
    assert "5292 元" in changed and "2 套 × 120 元" in changed
    note = send("note", "报价单备注改成含安装，7天交付").json()["reply"]
    assert "含安装，7天交付" in note and "5292 元" in note
    assert not quotes.get_all()


def test_wx_revision_never_crosses_customers_or_overwrites_web_edits(preview, quotes):
    send, _, _, model = preview
    send("rate", "单价1000/平方")
    assert send("save-first", "确认报价").headers["x-door-quote"] == "1"
    add_single_door(send, model)
    send("price", "单价1200/平方")
    assert send("save-second", "确认报价").headers["x-door-quote"] == "2"
    reply = send("named", "杭州张老板的报价单加运费200元").json()["reply"]
    assert "杭州张老板" in reply and "4520 元" in reply and "王老板" not in reply
    assert send("cancel", "取消报价").status_code == 200
    tool_reply(model, "quote_edit", target={"customer":"王老板"}, edits=[{"op":"add","label":"运费","price":300}])
    wrong = send("bad", "另加运费这部分收300块").json()["reply"]
    assert "报价合计" not in wrong
    saved = quotes.get_by_id(1)
    saved["noticeText"] = "网页已更新"
    quotes.update(1, saved)
    assert "已删除或修改" in send("stale", "报价单加运费300元").json()["reply"]
    assert len(quotes.get_all()) == 2


def test_quote_uses_actual_outer_size_minimum_and_count(preview, quotes):
    send, _, _, model = preview
    text = "改为单门，宽870高2120，内包套60斜包套，2樘"
    answer(model, text, door_type="单门", dw=870, dh=2120, has_inner=True,
           trim_back_in=60, trim_style_inner="斜包套", sl="2")
    confirm_change(send, "edit", text)
    info = send("price", "每平1000，帮我算一下").json()["reply"]
    assert "950 × 2160" in info and "2.0520 ㎡" in info and "4104 元" in info
    answer(model, "改为内开，可拆卸合页", sel_nk="内开", sel_hys="可拆卸合页")
    confirm_change(send, "hinge", "改为内开，可拆卸合页")
    info = send("detachable", "单价1000/平方").json()["reply"]
    assert "970 × 2170" in info and "2.1049 ㎡" in info and "4210 元" in info
    answer(model, "不要内包套", has_inner=False)
    confirm_change(send, "edit2", "不要内包套")
    assert "没有有效" in send("stale", "确认报价").json()["reply"]
    info = send("price2", "改成1100元/㎡").json()["reply"]
    assert "2 ㎡起算" in info and "4400 元" in info
    assert send("ok", "确认").content == b"quote-jpeg"
    assert quotes.get_by_id(1)["doorGroups"][0]["doorQuantity"] == 2


def test_quote_dual_trim_uses_cad_contours_and_linked_price(preview, quotes):
    send, _, _, model = preview
    text = "外包套160工字形，内包套60斜包套"
    answer(model, text, has_outer=True, trim_front_in=160, trim_style_outer="工字形",
           has_inner=True, trim_back_in=60, trim_style_inner="斜包套")
    confirm_change(send, "trim", text)
    info = send("offer", "单价1000/平方").json()["reply"]
    assert "内门套（另计）" in info and "× 700 元" in info
    assert send("ok", "确认报价").content == b"quote-jpeg"
    main, extra = quotes.get_by_id(1)["doorGroups"][0]["items"]
    assert main["unitPrice"] == 1000 and main["width"] > 1800
    assert extra["quantity"] > 0 and extra["unitPrice"] == 700


def test_quote_rejects_changed_web_task_before_saving(preview, quotes):
    import main
    send, *_ = preview
    task_id = send("line", "生成线稿").headers["x-door-task"]
    send("q", "单价1000元/平方")
    main.task_db.update_task(task_id, {"customer": "已在网页修改"})
    assert "保存未完成" in send("ok", "确认报价").json()["reply"]
    assert not quotes.get_all()
    assert main.task_db.get_task(task_id)["quote_status"] == "未报价"


def test_quotation_is_scoped_and_separate_from_paid_offers(preview, quotes):
    send, render, *_ = preview
    send("render", "生成效果图")
    send("quote", "给这单报价，单价1000元/平方")
    assert "先在 ERP" in send("stranger", "确认报价", peer="b").json()["reply"]
    assert "取消" in send("no", "取消").json()["reply"]
    send("late", "确认")
    send("quote2", "单价1200")
    with wx.db() as con:
        con.execute("UPDATE quote_offers SET expires=0")
    assert "没有有效" in send("expired", "确认").json()["reply"]
    send("quote3", "单价1200")
    send("new", "新单")
    assert "请先发" in send("stale", "确认报价").json()["reply"]
    assert not quotes.get_all()
    pricing.jpeg.assert_not_called()
    render.assert_not_called()


def test_quote_export_failure_or_revocation_does_not_save(preview, quotes):
    send, *_ = preview
    send("q", "报价每平1000元")
    pricing.jpeg.side_effect = OSError("template unavailable")
    assert "未新增" in send("ok", "确认报价").json()["reply"]
    pricing.jpeg.side_effect = lambda _: (wx.unbind({"uid": "A"}), b"jpg")[1]
    assert send("retry", "确认报价").status_code == 409
    assert not quotes.get_all()


def test_weixin_quote_ambiguous_or_unsupported_prices():
    for text in ["门宽改成1800，单价1000/平方", "报价单价-1000", "单价0元", "报个价", "单价1000或1100"]:
        assert pricing.intent(text) == "ask"
    assert pricing.intent("只算门框面积，单价900") == "custom"
    assert pricing.intent("给这单按1000.50元/㎡报价") == 1000.5
    assert pricing.intent("不要报价") == "cancel"
    assert pricing.intent("宽1000，高2200") is None
    assert pricing.intent("门宽1000平板") is None
    assert pricing.intent("门改成对开，单价1000/平方") == "ask"
    assert pricing.intent("单价-1000/平") == "ask"
    assert pricing.intent("单价1000元/樘") == "custom"
    assert pricing.intent("给这个门报个价，1000一平方") == 1000


def test_named_order_with_trailing_render_request_never_prints_plain_sheet(preview, setup):
    send, render, _, model = preview
    app = setup[0].app.state
    model.reset_mock()
    model.side_effect = AssertionError("明确的效果图订单不应交给接单模型重判")
    phrase = "杭州张老板的对开门 生成订单线稿图，带正面效果图的！"
    prompt = send("ask", phrase).json()["reply"]
    assert "正面效果图订单" in prompt and "需渲染正面" in prompt and "确认" in prompt
    render.assert_not_called()
    assert send("ok", "确认").content == b"composite"
    assert send("repeat", "带正面效果图的订单图").content == b"composite"
    assert send("again", phrase).content == b"composite"
    render.assert_called_once()
    assert app.render_weixin_order.call_count == 3
    assert set(app.render_weixin_order.call_args.args[1]) == {"front"}
    app.render_weixin_sheet.assert_not_called()
    model.assert_not_awaited()


def test_order_reference_must_match_the_current_draft(preview, setup):
    send, render, _, model = preview
    for who in ("另一客户的对开门", "杭州张老板的单门"):
        reply = send(who, who + "生成订单线稿图，带正面效果图的！").json()["reply"]
        assert "核对当前客户和门型" in reply
    # An unfamiliar phrasing must not fall back to a plain sheet when the model misses half the request.
    model.return_value = {"choices": [{"message": {"content": json.dumps(
        {"fields": {}, "questions": [], "drawing": "sheet"})}}]}
    assert "本次未出图" in send("miss", "正面效果图能放在订单里一起发来吗").json()["reply"]
    assert "未调用" in send("confirm", "确认生成效果图").json()["reply"]
    setup[0].app.state.render_weixin_sheet.assert_not_called()
    render.assert_not_called()


def test_natural_composite_and_grounded_lookup(preview, setup):
    send, render, _, model = preview
    for phrase in ("直接生成带正面效果图的订单线稿图", "帮我出一张带效果图的订货单", "来个正面效果图订单"):
        assert wx.drawing_request(phrase) == "front"
    assert wx.drawing_request("生成带反面效果图的线稿") == "back"
    assert wx.drawing_request("生成订单图，带背面效果图的！") == "back"
    assert wx.drawing_request("出一张订货单，附上正反面效果图") == "both"
    assert wx.drawing_request("生成订单线稿图，要带正面效果图") == "front"
    assert wx.drawing_request("生成订单效果图") == "front"
    assert wx.drawing_request("生成订单正反面效果图") == "both"
    assert wx.drawing_request("不要生成订单图，带正面效果图的") is None
    assert wx.drawing_request("门宽改为1800，再生成订单图，带正面效果图") is None
    assert wx.drawing_request("生成带正反面效果图的订单") == "both"
    assert wx.drawing_request("生成效果图") == "effect"
    assert not wx.drawing_request("不要生成带正面效果图的订单线稿图")
    assert "正面效果图订单" in send("order", "直接生成带正面效果图的订单线稿图").json()["reply"]
    assert send("ok", "确认").content == b"composite"
    for key, raw, question in [
        ("draw", {"drawing": "front"}, "把这张做成彩色正面的订货单"),
        ("lookup", {"lookup": ["dw", "ys", "gdmc", "apiKey"]}, "这单宽多少，什么颜色，什么项目？"),
    ]:
        content = json.dumps({"fields": {}, "questions": [], **raw})
        model.return_value = {"choices": [{"message": {"content": content}}]}
        response = send(key, question)
        if key == "draw":
            assert response.content == b"composite"
        else:
            text = response.json()["reply"]
            assert "1800" in text and "2号色" in text and "未填写" in text and "apiKey" not in text
    assert render.call_count == 1
    assert setup[0].app.state.render_weixin_order.call_count == 2


def test_edit_sides_and_model_change(preview):
    send, render, _, _ = preview
    send("offer", "生成正反面效果图订单")
    send("ok", "确认")
    assert "指定" in send("both", "修改效果图：换色").json()["reply"]
    assert "共 1 张" in send("edit", "修改反面效果图：换色，正面不变").json()["reply"]
    effect.render_db.update_model_config(effect._model()["id"], {"name": "新配置"})
    assert "未调用" in send("invalid", "确认").json()["reply"]
    assert render.call_count == 2
    send("edit2", "修改反面效果图：换色")
    assert send("accept", "确认").content == b"composite"
    assert render.call_count == 3 and "反面" in render.call_args.args[0].prompt


def test_upgrade_keeps_existing_front_for_order(preview, setup):
    send, render, _, _ = preview
    send("preview", "生成效果图")
    send("ok", "确认")
    # Reproduce the pre-upgrade schema in the isolated fixture database.
    with sqlite3.connect(wx.DATABASE) as con:
        con.execute("ALTER TABLE effects RENAME TO current_effects")
        con.execute("CREATE TABLE effects (draft_id TEXT PRIMARY KEY, offer TEXT, expires INTEGER,"
                    "task_id TEXT, started INTEGER)")
        con.execute("INSERT INTO effects SELECT draft_id,offer,expires,task_id,started FROM current_effects")
    assert send("reuse", "生成正面效果图订单").content == b"composite"
    assert set(setup[0].app.state.render_weixin_order.call_args.args[1]) == {"front"}
    render.assert_called_once()


def test_pre_fix_trim_render_is_not_reused_or_billed_without_confirmation(preview):
    send, render, _, model = preview
    answer(model, "外包套160工字形", has_outer=True, trim_front_in=160, trim_style_outer="工字形")
    confirm_change(send, "trim", "外包套160工字形")
    send("preview", "生成效果图")
    send("ok", "确认")
    task = effect.render_db.list_tasks()[0]
    assert "外包套：工字形包套" in task["prompt"]
    effect.render_db.update_task(task["id"], {"prompt": task["prompt"].replace("工字形包套", "工字形")})
    assert "停止复用" in send("view", "查看效果图").json()["reply"]
    reply = send("order", "生成正面效果图订单").json()["reply"]
    assert "停止复用" in reply and "费用" in reply
    render.assert_called_once()
    assert send("again", "确认").content == b"composite"
    assert send("reuse", "生成正面效果图订单").content == b"composite"
    assert render.call_count == 2


def test_order_uses_cached_front_and_only_bills_for_missing_back(preview, setup):
    send, render, line, model = preview
    compose = setup[0].app.state.render_weixin_order
    send("preview", "生成效果图")
    assert send("ok", "确认").headers["content-type"] == "image/jpeg"
    for phrase in ("生成正面效果图订单", "放到线稿图的正面上去！"):
        assert send(phrase, phrase).content == b"composite"
        assert set(compose.call_args.args[1]) == {"front"}
    render.assert_called_once()
    front_path = compose.call_args.args[1]["front"]
    prompt = send("both", "生成正面、反面效果图订单！").json()["reply"]
    assert "需渲染反面" in prompt and "1 张" in prompt and "费用" in prompt
    assert send("approve", "确认").content == b"composite"
    paths = compose.call_args.args[1]
    assert paths["front"] == front_path and paths["back"] != front_path
    assert [call.args[1] for call in line.call_args_list] == ["front", "back"]
    assert "反面款式" in render.call_args.args[0].prompt and "正面款式" not in render.call_args.args[0].prompt
    assert "已处理" in send("approve", "确认").json()["reply"]
    assert send("view", "查看效果图").content == b"composite"
    assert compose.call_args.args[1] == paths
    effect.render_db.model_configs.save([])
    assert send("back", "生成反面效果图订单").content == b"composite"
    assert compose.call_args.args[1] == {"back": paths["back"]}
    assert render.call_count == 2 and model.await_count == 2


def test_back_only_cancel_expiry_and_edits(preview, setup):
    send, render, line, model = preview
    assert "需渲染反面" in send("1", "生成反面效果图订单").json()["reply"]
    send("2", "取消")
    assert "未调用" in send("3", "确认生成效果图").json()["reply"]
    send("4", "生成正反面效果图订单")
    with wx.db() as con:
        con.execute("UPDATE effects SET expires=0")
    assert "未调用" in send("5", "确认").json()["reply"]
    render.assert_not_called()
    send("6", "生成反面效果图订单")
    assert send("7", "确认").content == b"composite"
    assert line.call_args.args[1] == "back"
    assert set(setup[0].app.state.render_weixin_order.call_args.args[1]) == {"back"}
    answer(model, "改宽1850", dw=1850)
    confirm_change(send, "8", "改宽1850")
    assert "2 张" in send("9", "生成双面效果图订单").json()["reply"]
    render.assert_called_once()
    assert wx.drawing_request("宽改1850再生成正面效果图订单") is None
    assert wx.drawing_request("不要生成反面效果图订单") is None


def test_slow_two_sided_order_keeps_choice_and_never_auto_retries(preview, setup, monkeypatch):
    send, render, _, _ = preview
    monkeypatch.setattr(effect, "WAIT_SECONDS", 0)
    assert "2 张" in send("1", "生成正面、反面效果图订单").json()["reply"]
    render.assert_not_called()
    assert "查看效果图" in send("2", "确认").json()["reply"]
    assert send("3", "查看效果图").content == b"composite"
    assert set(setup[0].app.state.render_weixin_order.call_args.args[1]) == {"front", "back"}
    assert render.call_count == 2


@pytest.mark.parametrize("command,sides", [
    ("生成效果图", set()), ("生成正面效果图订单", {"front"}),
    ("生成反面效果图订单", {"back"}), ("生成双面效果图订单", {"front", "back"}),
])
def test_auto_delivery_scoped_once_and_manual_recovery(preview, setup, command, sides):
    send, render, _, model = preview
    assert "费用" in send("offer", command).json()["reply"]
    render.assert_not_called()
    ack = send("approval", "确认", auto_delivery=True).json()
    ticket = ack["delivery"]
    assert "直接" in ack["reply"] and "delivery" not in send("approval", "确认", auto_delivery=True).json()
    assert send("approval", "", delivery=ticket, peer="b").json()["status"] == "stale"
    task_id = effect.render_db.list_tasks()[0]["id"]
    effect.render_db.update_task(task_id, {"status": "running"})
    assert send("approval", "", delivery=ticket).json() == {"status": "pending"}
    assert "直接" in send("status", "生成了没有？").json()["reply"]
    effect.render_db.update_task(task_id, {"status": "completed"})
    pushed = send("approval", "", delivery=ticket)
    assert pushed.headers["content-type"] == "image/jpeg"
    if sides:
        assert set(setup[0].app.state.render_weixin_order.call_args.args[1]) == sides
    else:
        assert Image.open(io.BytesIO(pushed.content)).size == (64, 48)
    assert send("approval", "", delivery=ticket).json() == {"status": "stale"}
    assert send("resend", "查看效果图").content == pushed.content
    assert render.call_count == max(1, len(sides)) and model.await_count == 2


@pytest.mark.parametrize("action", ["新单", "查看效果图", "改宽1850", "unbind"])
def test_delivery_invalidated_by_order_change_or_manual_retrieval(preview, action):
    send, render, _, model = preview
    send("offer", "生成效果图")
    ticket = send("ok", "确认", auto_delivery=True).json()["delivery"]
    if action == "unbind":
        wx.unbind({"uid": "A"})
    else:
        answer(model, action, dw=1850)
        if action == "改宽1850":
            confirm_change(send, "next", action)
        else:
            send("next", action)
    assert send("poll", "", delivery=ticket).json() == {"status": "stale"}
    render.assert_called_once()


def test_auto_delivery_reports_failure_without_retry(preview):
    send, render, _, _ = preview
    render.side_effect = service.ProviderError("private")
    send("offer", "生成效果图")
    ticket = send("ok", "确认", auto_delivery=True).json()["delivery"]
    result = send("poll", "", delivery=ticket).json()
    assert result["status"] == "failed" and "失败" in result["reply"] and "private" not in result["reply"]
    render.assert_called_once()


def test_partial_order_failure_reuses_completed_side(preview):
    send, render, _, _ = preview
    def fail_back(request):
        if "反面款式" in request.prompt:
            raise service.ProviderError("private")
        return render.return_value
    render.side_effect = fail_back
    send("1", "生成正面和反面效果图订单")
    assert "反面效果图生成失败" in send("2", "确认").json()["reply"]
    assert "失败" in send("3", "查看效果图").json()["reply"]
    assert "需渲染反面" in send("4", "生成正反面效果图订单").json()["reply"]
    assert render.call_count == 2


def test_real_order_plot_preserves_other_view_and_annotation_area(preview, setup):
    import numpy as np
    import main
    from PIL import ImageOps
    from rendering.cad_line_art import door_bounds
    from rendering.cad_sheet_jpg import _fit_plot_window

    send, render, _, model = preview
    app = setup[0].app.state
    app.render_weixin_side = main._weixin_side
    app.render_weixin_order = Mock(wraps=main._weixin_order)
    # Distinct solid swatches with white margins stand in for paid renders.
    def fake_render(request):
        color = (180, 80, 30) if "正面款式" in request.prompt else (40, 75, 150)
        buf = io.BytesIO()
        ImageOps.expand(Image.new("RGB", (220, 300), color), border=35, fill="white").save(buf, "PNG")
        return {"images": [{"type": "b64_json", "src": base64.b64encode(buf.getvalue()).decode()}]}

    render.side_effect = fake_render
    answer(model, "外包套160工字形", has_outer=True, trim_front_in=160, trim_style_outer="工字形")
    confirm_change(send, "trim", "外包套160工字形")
    assert "2 张" in send("both", "生成正面、反面效果图订单").json()["reply"]
    response = send("ok", "确认")
    assert response.headers["content-type"] == "image/jpeg", response.text[:150]
    form = app.render_weixin_order.call_args.args[0]
    key, source, _ = main._cached_cad(main.CADRequest(**form))
    sheet, _ = main._cached_cad_sheet_jpg(key, source)
    bounds = door_bounds(source.decode())
    assert bounds["front"][1] - bounds["front"][0] == 2080
    assert bounds["back"][1] - bounds["back"][0] == 1800
    size = (5940, 4200)
    left, right, bottom, top = _fit_plot_window(sheet["cadBBox"], size)
    def pixels(data):
        with Image.open(io.BytesIO(data)) as image:
            assert image.size == size and len(data) < 10 * 1024 * 1024
            return np.asarray(image.resize((1188, 840))).astype(int)

    original = pixels(sheet["content"])
    both = pixels(response.content)
    front = pixels(send("front", "生成正面效果图订单").content)
    for side, color in (("front", [180, 80, 30]), ("back", [40, 75, 150])):
        x0, x1, y0, y1 = bounds[side]
        x = round((x0 - left) * 1188 / (right - left))
        y = round((top - y1) * 840 / (top - bottom))
        w = round((x1 - x0) * 1188 / (right - left))
        h = round((y1 - y0) * 840 / (top - bottom))
        region = np.s_[y+2:y+h-2, x+2:x+w-2]
        assert np.abs(both[region] - color).max() < 10
        expected = both if side == "front" else original
        assert np.abs(front[region] - expected[region]).max() < 10
        both[y-3:y+h+3, x-3:x+w+3] = original[y-3:y+h+3, x-3:x+w+3]
    assert np.abs(both - original).max() < 10
    assert render.call_count == 2


def test_panel_message_draws_two_real_back_stripes_not_title_text(preview, setup, tmp_path):
    import ezdxf
    import main
    from drawing import _hatch_bounds
    from rendering.cad_line_art import door_bounds
    from rendering.cad_sheet_jpg import _fit_plot_window

    send, _, _, model = preview
    text = "反面款式：品借款，背面门板设置：三列式，锁边180mm 中间板子100mm竖条款  指纹锁：无"
    answer(model, text, fmks="品借款，三列式，锁边180mm 中间板子100mm竖条款", fingerprint_lock="无")
    confirm_change(send, "panel", text)
    reply = send("panel-result", "查看草稿").json()["reply"]
    assert "反面款式：品借款" in reply and "反面门板B区填充：竖条" in reply
    plot = setup[0].app.state.render_weixin_sheet = Mock(wraps=main._weixin_sheet)
    response = send("print", "生成线稿图！")
    assert response.headers["content-type"] == "image/jpeg", response.text[:160]
    form = plot.call_args.args[0]
    assert form["fmks"] == "品借款" and form["zmks"] == "平板"
    assert not form["back_panel_same_as_front"] and form["door_panel_style"] == "无造型"
    assert form["back_door_panel_style"] == "三列式布局"
    assert [form["back_panel_three_col_" + k] for k in "abc"] == [180, 100, 0]
    assert [form["back_panel_fill_" + k] for k in "abc"] == ["", "竖条", ""]
    key, source, _ = main._cached_cad(main.CADRequest(**form))
    sheet, _ = main._cached_cad_sheet_jpg(key, source)
    drawing = ezdxf.read(io.StringIO(source.decode()))
    left, right, _, _ = door_bounds(source.decode())["back"]
    stripes = sorted(_hatch_bounds(h) for h in drawing.modelspace().query("HATCH")
                     if h.dxf.layer == "A-DOOR-HATCH")
    assert len(stripes) == 2
    for x0, _, x1, _ in stripes:
        assert left < x0 < x1 < right and x1 - x0 == pytest.approx(100)
    image = Image.open(io.BytesIO(response.content))
    xmin, xmax, ymin, ymax = _fit_plot_window(sheet["cadBBox"], image.size)
    for x0, y0, x1, y1 in stripes:
        # Exclude both panel outlines: the JPEG must contain actual vertical fill lines.
        x = round((x0 + 8 - xmin) * image.width / (xmax - xmin))
        end = round((x1 - 8 - xmin) * image.width / (xmax - xmin))
        y = round((ymax - (y0 + y1) / 2) * image.height / (ymax - ymin))
        stripe = image.crop((x, y - 60, end, y + 60)).convert("L")
        assert min(stripe.resize((stripe.width, 1)).getdata()) < 160
    image.thumbnail((1500, 1100))
    image.save(tmp_path / "panel-preview.jpg", quality=95)
    assert stripes[1][0] - stripes[0][2] == pytest.approx(362)


def test_panel_edit_does_not_replace_product_name_and_old_fields_block_print(preview, setup):
    send, _, _, model = preview
    text = "正面门板设置：三列式，锁边160毫米，中间区宽80mm竖条"
    answer(model, text, zmks="竖条款")
    confirm_change(send, "panel", text)
    plot = setup[0].app.state.render_weixin_sheet = Mock(return_value=b"jpg")
    send("print", "生成线稿")
    form = plot.call_args.args[0]
    assert form["zmks"] == "平板" and form["panel_fill_b"] == "竖条"
    assert [form["panel_three_col_" + k] for k in "abc"] == [160, 80, 0]
    assert "门板设置" in wx.review([{"key": "fmks", "value": "品借款，三列式，锁边180mm"}], []).required


def sample_image(rgb=(82, 78, 92)):
    buf = io.BytesIO()
    Image.new("RGB", (50, 100), rgb).save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def test_design_collects_parts_before_one_render_and_keeps_order(preview, setup):
    send, render, line, model = preview
    model.reset_mock()
    command = "参考图：门板、门套、盘龙、门框花枝、造型线条，生成正面效果图订单；要求：圆仅定位"
    assert "门扇" in send("parts", command).json()["reply"]
    assert "第 2 张" in send("first-pic", "", images=[sample_image()]).json()["reply"]
    assert "第 2 张" in send("progress", "查看参考图").json()["reply"]
    assert "已收 1/5" in send("first-pic", "", images=[sample_image()]).json()["reply"]
    assert "门套" in send("early", "确认").json()["reply"]
    assert "第 5 张" in send("more", "", images=[sample_image()] * 3).json()["reply"]
    offer = send("last", "", images=[sample_image()]).json()["reply"]
    assert "杭州张老板" in offer and "确认" in offer and "圆仅定位" in offer and "正面效果图订单" in offer
    assert "3.圆盘" in offer and "4.门框花枝" in offer
    assert "确认" in send("quoted", "确认", quoted=True).json()["reply"]
    render.assert_not_called()
    assert send("yes", "确认").content == b"composite"
    render.assert_called_once()
    req = render.call_args.args[0]
    assert req.count == 1 and req.labeled_prompt
    assert [r["targetRole"] for r in req.all_references] == ["panel", "trim", "panel", "frame", "panel"]
    assert all(word in req.prompt for word in ["图4：圆盘造型", "圆仅定位", "图5：花件", "图1的门框", "图6：造型线条"])
    assert line.call_args.args[0]["zmks"] == "平板"
    send("yes", "确认")
    assert send("repeat", "生成正面效果图订单").content == b"composite"
    render.assert_called_once()
    model.assert_not_awaited()
    with wx.db() as con:
        assert not con.execute("SELECT 1 FROM design_refs").fetchone()


def test_design_auto_matches_and_accepts_new_notes_without_losing_images(preview):
    send, render, _, _ = preview
    assert "自动匹配" in send("start", "参考图：两张").json()["reply"]
    send("images", "", images=[sample_image()] * 2)
    assert "圆内做盘龙" in send("note", "要求：圆内做盘龙").json()["reply"]
    offer = send("adjust", "颜色深一点").json()["reply"]
    assert "圆内做盘龙" in offer and "自动匹配" in offer and "深一点" in offer
    render.assert_not_called()
    assert send("approve", "确认").content.startswith(b"\xff\xd8")
    render.assert_called_once()
    req = render.call_args.args[0]
    assert len(req.all_references) == 2 and "图3：自动匹配" in req.prompt and "圆内做盘龙" in req.prompt


@pytest.mark.parametrize("phrase,order", [
    ("参考我的参考图生成效果图", "first"), ("根据我给的参考图生成对应的效果图", "first"),
    ("按这张图生成效果图", "together"), ("参考这张图的门扇款式出效果图", "last"),
    ("我发你一张参考图，按这个做效果图", "last"), ("参考门扇款式", "first"),
])
def test_wx_picture_understands_message_order(preview, phrase, order):
    send, render, _, model = preview
    model.reset_mock()
    if order == "first":
        assert "想怎么用" in send("photo", "", images=[sample_image()]).json()["reply"]
    reply = send("phrase", phrase, images=[sample_image()] if order == "together" else []).json()["reply"]
    if order == "last":
        assert "已收 0/1" in reply
        reply = send("photo", "", images=[sample_image()]).json()["reply"]
    assert "确认" in reply and "杭州张老板" in reply and "参考图" in reply and "最近订单" not in reply
    render.assert_not_called()
    assert send("ok", "确认").content.startswith(b"\xff\xd8")
    req = render.call_args.args[0]
    assert phrase in req.prompt and len(req.all_references) == 1 and not req.style_reference
    model.assert_not_awaited()


def test_wx_picture_model_picks_part_and_keeps_images_private(preview):
    send, render, _, model = preview
    send("photo", "", images=[sample_image()])
    tool_reply(model, "effect", referenceParts=["门框"])
    reply = send("use", "就要它这个门框的样子").json()["reply"]
    assert "1.门框" in reply and "确认" in reply
    assert "base64" not in str(model.call_args.kwargs["json"]["messages"])
    send("ok", "确认")
    assert render.call_args.args[0].all_references[0]["targetRole"] == "frame"
    add_single_door(send, model)
    send("photo2", "", images=[sample_image()])
    reply = send("switch", "杭州张老板 按参考图生成正面效果图订单").json()["reply"]
    assert "杭州张老板" in reply and "已收 0/1" in reply
    assert "已收 0/1" in send("early", "确认").json()["reply"]
    reply = send("other", "参考这张图生成王老板的订单效果图", images=[sample_image()]).json()["reply"]
    assert "王老板" in reply and "正面效果图订单" in reply and "确认" in reply
    reply = send("unknown-reference-customer", "参考这张图生成李老板的效果图", images=[sample_image()]).json()["reply"]
    assert "没找到" in reply and "李老板" in reply
    render.assert_called_once()


def test_wx_picture_multiple_unassigned_then_auto_match(preview):
    send, render, _, model = preview
    model.reset_mock()
    send("photo", "", images=[sample_image()])
    assert "收到 2 张" in send("photo2", "", images=[sample_image()]).json()["reply"]
    assert "想怎么用" in send("unclear", "确认").json()["reply"]
    offer = send("spec", "按这些图生成效果图").json()["reply"]
    assert "2.自动匹配" in offer and "确认" in offer
    render.assert_not_called()
    send("ok", "确认")
    assert len(render.call_args.args[0].all_references) == 2
    model.assert_not_awaited()


def test_wx_picture_caption_model_must_not_fill_order(preview):
    send, render, _, model = preview
    tool_reply(model, "effect", referenceParts=["门套"])
    response = send("picture", "门套就照这个样子做", images=[sample_image()]).json()["reply"]
    assert "确认" in response and "1.门套" in response
    render.assert_not_called()
    send("ok", "确认")
    assert render.call_args.args[0].all_references[0]["targetRole"] == "trim"
    tool_reply(model, "resize", axis="dh", delta=50)
    assert "想怎么用" in send("bad", "按这个风格做", images=[sample_image()]).json()["reply"]
    assert "2400" in send("check", "查看草稿").json()["reply"]
    render.assert_called_once()


def test_design_rejects_wrong_order_stale_or_changed_refs(preview):
    send, render, _, model = preview
    add_single_door(send, model)
    command = "参考图：定位图、花枝"
    images = [sample_image()] * 2
    assert "本批未采用" in send("many", command, images=images+[sample_image()]).json()["reply"]
    assert "已取消" in send("cancel", "取消").json()["reply"]
    assert "确认" in send("parts", command, images=images).json()["reply"]
    send("switch", "切换到杭州张老板")
    send("back", "切换到王老板")
    assert "未调用" in send("no", "确认生成效果图").json()["reply"]
    send("parts2", command, images=images)
    with wx.db() as con:
        con.execute("UPDATE design_refs SET expires=0")
    assert "已失效" in send("expire", "确认").json()["reply"]
    send("parts3", command, images=images)
    with wx.db() as con:
        con.execute("UPDATE design_refs SET payload=replace(payload,'花枝','门框')")
    assert "未调用" in send("invalid", "确认").json()["reply"]
    render.assert_not_called()
    send("parts4", "正面门板参考图")
    assert "确认" in send("pic", "", images=[sample_image()]).json()["reply"]
    assert send("ok", "确认").content.startswith(b"\xff\xd8")
    assert "图2：门扇款式" in render.call_args.args[0].prompt
    render.assert_called_once()


def test_weixin_customer_swatch_replaces_old_render_without_editing_draft(preview, setup):
    send, render, _, model = preview
    add_single_door(send, model, "钱国军")
    send("old", "生成正面效果图订单")
    assert send("confirm-old", "确认").content == b"composite"
    assert not render.call_args.args[0].all_references
    send("switch", "切换到杭州张老板")
    model.reset_mock()
    app = setup[0].app.state
    wait = send("want", "钱国军 效果图颜色参考这个 生成订单效果图").json()["reply"]
    assert "钱国军" in wait and "正面效果图订单" in wait and "颜色样板" in wait
    assert "颜色样板" in send("too-early", "确认").json()["reply"]
    assert "色板重新渲染" in send("photo", "", images=[sample_image()]).json()["reply"]
    prompt = send("color", "如图颜色").json()["reply"]
    assert "钱国军" in prompt and "需渲染正面" in prompt and "确认" in prompt
    assert render.call_count == 1
    assert send("yes", "确认").content == b"composite"
    assert render.call_count == 2
    request = render.call_args.args[0]
    assert request.line_art["role"] == "line_art" and request.all_references == [request.style_reference]
    assert "图2是颜色样板" in request.prompt and "颜色：3号色" not in request.prompt
    with Image.open(request.style_reference["filePath"]) as image:
        assert image.size == (50, 100)
        assert max(abs(a - b) for a, b in zip(image.getpixel((0, 0)), (82, 78, 92))) <= 3
    form, sides = app.render_weixin_order.call_args.args
    assert form["dhdw"] == "钱国军" and form["ys"] == "3号色" and list(sides) == ["front"]
    assert send("get", "查看效果图").content == b"composite"
    assert send("repeat", "生成正面效果图订单").content == b"composite"
    assert render.call_count == 2
    with wx.db() as con:
        assert not con.execute("SELECT 1 FROM swatches").fetchone()
    model.assert_not_awaited()


def test_color_sample_is_scoped_and_must_be_approved(preview, setup):
    send, render, _, model = preview
    add_single_door(send, model)
    command = "王老板 按这个颜色生成订单效果图"
    assert "未找到" in send("unknown", "另一客户 按这个颜色生成订单效果图", images=[sample_image()]).json()["reply"]
    assert "只发一张" in send("many", command, images=[sample_image()] * 2).json()["reply"]
    assert "确认" in send("offer", command, images=[sample_image()]).json()["reply"]
    send("switch", "切换到杭州张老板")
    send("back", "切换到王老板")
    assert "未调用" in send("stale", "确认生成效果图").json()["reply"]
    send("again", command, images=[sample_image()])
    with wx.db() as con:
        con.execute("UPDATE swatches SET image=?", (b"not-the-approved-image",))
    assert "未调用" in send("tampered", "确认").json()["reply"]
    send("third", command, images=[sample_image()])
    with wx.db() as con:
        con.execute("UPDATE swatches SET expires=0")
    assert "失效" in send("expired", "确认").json()["reply"]
    send("last", command, images=[sample_image()])
    send("cancel", "取消")
    assert "未调用" in send("no", "确认生成效果图").json()["reply"]
    render.assert_not_called()


def test_color_sample_single_preview_auto_delivery(preview, monkeypatch):
    send, _, _, model = preview
    model.reset_mock()
    start = Mock()
    monkeypatch.setattr(effect, "start", start)
    prompt = send("preview", "按这个颜色生成效果图", images=[sample_image()]).json()["reply"]
    assert "正面效果图" in prompt and "效果图订单" not in prompt
    result = send("ok", "确认", auto_delivery=True).json()
    assert "delivery" in result
    job, = start.call_args.args[0].jobs
    assert job.request.style_reference and start.call_args.args[0].mode == "preview"
    model.assert_not_awaited()


def test_color_sample_trailing_customer_and_missing_attachment(preview):
    send, render, _, model = preview
    add_single_door(send, model)
    model.reset_mock()
    assert "还没有收到" in send("lost", "如图颜色").json()["reply"]
    prompt = send("tail", "按这个颜色给杭州张老板生成订单效果图").json()["reply"]
    assert "杭州张老板" in prompt and "颜色样板" in prompt
    assert "未使用旧色板" in send("bad", "", images=["data:image/png;base64,AA=="]).json()["reply"]
    prompt = send("retry", "", images=[sample_image()]).json()["reply"]
    assert "杭州张老板" in prompt and "色板重新渲染" in prompt
    render.assert_not_called()
    model.assert_not_awaited()


def test_color_sample_before_quoted_order_retry_and_followup(preview, setup):
    send, render, _, model = preview
    add_single_door(send, model, "钱国军")
    send("prior", "生成正面效果图订单")
    assert send("prior-ok", "确认").content == b"composite"
    model.reset_mock()
    recap = send("understand", "你能理解我的意思吗").json()["reply"]
    assert "钱国军" in recap and "正面效果图订单" in recap and "没有待确认的新色板" in recap
    staged = send("photo", "", images=[sample_image()]).json()["reply"]
    assert "钱国军" in staged and "已收到一张图片" in staged and "按图录入" in staged
    prompt = send("redo", "重新生成效果图", quoted=True).json()["reply"]
    assert "正面效果图订单" in prompt and "微信色板" in prompt
    prompt = send("darker", "颜色深一点!").json()["reply"]
    assert all(word in prompt for word in ("钱国军", "正面效果图订单", "微信色板", "颜色深一点", "确认"))
    assert "3号色" not in prompt
    recap = send("review", "你明白我的意思吗？").json()["reply"]
    assert "微信色板" in recap and "颜色深一点" in recap
    render.assert_called_once()
    assert send("render", "确认").content == b"composite"
    assert "已处理" in send("render", "确认").json()["reply"]
    assert render.call_count == 2
    request = render.call_args.args[0]
    assert "图2色板基础上，颜色深一点" in request.prompt and "3号色" not in request.prompt
    assert request.style_reference["originalName"] == "wechat-color.jpg"
    form, sides = setup[0].app.state.render_weixin_order.call_args.args
    assert form["dhdw"] == "钱国军" and form["ys"] == "3号色" and list(sides) == ["front"]
    model.assert_not_awaited()


def test_color_sample_tone_revises_offer_without_changing_production_color(preview):
    send, render, _, model = preview
    model.reset_mock()
    send("redo", "重新生成效果图")
    assert "颜色深一点" in send("dark", "颜色深一点！").json()["reply"]
    prompt = send("light", "再浅一点").json()["reply"]
    assert "杭州张老板" in prompt and "颜色浅一点" in prompt and "颜色深一点" not in prompt
    render.assert_not_called()
    assert send("go", "确认").content.startswith(b"\xff\xd8")
    request = render.call_args.args[0]
    assert "颜色浅一点" in request.prompt and "颜色深一点" not in request.prompt and "2号色" in request.prompt
    assert not request.style_reference
    assert "2号色" in send("check", "查看草稿").json()["reply"]
    model.assert_not_awaited()


def test_color_sample_model_receives_only_context_and_cannot_approve(preview):
    send, render, _, model = preview
    send("initial", "生成效果图")
    send("pic", "", images=[sample_image()])
    offer = send("order", "生成订单效果图").json()["reply"]
    assert "正面效果图订单" in offer and "微信色板" in offer
    tool_reply(model, "darken")
    revised = send("shade", "这回门板的明度往下压一点").json()["reply"]
    assert "颜色深一点" in revised and "微信色板" in revised and "正面效果图订单" in revised
    payload = json.loads(model.call_args.kwargs["json"]["messages"][1]["content"])
    assert json.loads(payload["context"])["render"] == {"mode": "front", "hasSwatch": True, "tone": ""}
    assert "base64" not in payload["context"]
    assert "需渲染" not in send("wrong", "这回门板的明度往上提一点").json()["reply"]
    assert "未调用" in send("no", "确认渲染").json()["reply"]
    render.assert_not_called()


def test_color_sample_quoted_retry_without_swatch_and_followup(preview):
    send, render, _, model = preview
    send("order", "生成订单效果图")
    assert send("paid", "确认").content == b"composite"
    model.reset_mock()
    retry = send("repaint", "重新生成效果图", quoted=True).json()["reply"]
    assert "正面效果图订单" in retry and "微信色板" not in retry
    darker = send("tone", "颜色深一点").json()["reply"]
    assert "正面效果图订单" in darker and "颜色深一点" in darker
    assert send("yes", "确认").content == b"composite"
    request = render.call_args.args[0]
    assert request.style_reference["role"] == "previous" and "颜色深一点" in request.prompt
    model.assert_not_awaited()


def test_color_sample_can_be_redirected_to_intake(preview, monkeypatch):
    send, render, _, _ = preview
    send("render", "生成效果图")
    send("pic", "", images=[sample_image()])
    extract = AsyncMock(return_value={"fields": [], "questions": []})
    monkeypatch.setattr(wx, "extract_fields", extract)
    send("ocr", "按图录入")
    assert extract.call_args.args[0].images[0].startswith("data:image/jpeg;base64,")
    assert "还没有收到" in send("lost", "如图颜色").json()["reply"]
    assert "未调用" in send("no", "确认渲染").json()["reply"]
    render.assert_not_called()


def test_color_sample_photo_is_not_a_paid_request(preview):
    send, render, _, model = preview
    send("ask", "生成正面效果图订单")
    send("pic", "", images=[sample_image()])
    assert "色板重新渲染" in send("premature", "确认").json()["reply"]
    assert "颜色深一点" in send("dark", "调深一些").json()["reply"]
    send("stop", "取消")
    assert "未调用" in send("late", "确认渲染").json()["reply"]
    assert "还没有收到" in send("lost", "如图颜色").json()["reply"]
    render.assert_not_called()


def test_effect_confirmation_and_cached_image(preview):
    send, render, front, model = preview
    offer = send("offer", "生成效果图！").json()["reply"]
    assert all(s in offer for s in ("可能产生费用", "2号色", "确认", "1800"))
    assert "订货单位" not in offer
    render.assert_not_called()
    front.assert_not_called()
    result = send("approved", "确认")
    assert result.headers["content-type"] == "image/jpeg" and Image.open(io.BytesIO(result.content)).size == (64, 48)
    assert front.call_args.args[0]["dw"] == 1800
    request = render.call_args.args[0]
    assert request.count == 1 and request.size == "2k"
    assert "杭州张老板" not in request.prompt and "2号色" in request.prompt
    assert "门框压住门扇" in request.prompt and "等距竖条" in request.prompt
    assert Path(request.line_art["filePath"]).read_bytes() == front.return_value
    assert "已处理" in send("approved", "确认").json()["reply"]
    assert "未调用" in send("retry", "确认生成效果图").json()["reply"]
    assert send("get", "查看效果图").content == result.content
    assert "先在 ERP" in send("other", "查看效果图", peer="b").json()["reply"]
    send("reset", "新单")
    assert "暂无" in send("get2", "查看效果图").json()["reply"]
    render.assert_called_once()
    assert model.await_count == 2


def test_effect_rejects_cancel_expiry_changes_and_ambiguous_replies(preview):
    send, render, front, model = preview
    for step in ("取消", "过期", "变更", "是的", "门宽改成1850，再生成线稿"):
        send("offer" + step, "生成效果图！")
        if step == "过期":
            with wx.db() as con:
                con.execute("UPDATE effects SET expires=0")
        elif step == "变更":
            config = effect.render_db.list_model_configs()[0]
            effect.render_db.update_model_config(config["id"], {"name": "新配置"})
        else:
            answer(model, step, **({"dw": 1850} if "1850" in step else {}))
            if "1850" in step:
                confirm_change(send, step, step)
            else:
                send(step, step)
        assert "未调用" in send("approve" + step, "确认生成效果图").json()["reply"]
    assert "1850" in send("last", "生成效果图").json()["reply"]
    effect.render_db.model_configs.save([])
    assert "没有可用" in send("unavailable", "确认生成效果图").json()["reply"]
    front.assert_not_called()
    render.assert_not_called()


def test_plain_language_intent_can_offer_but_never_approve(preview):
    send, render, _, model = preview
    def intent(value):
        payload = json.dumps({"fields": {}, "questions": [], "drawing": value})
        model.return_value = {"choices": [{"message": {"content": payload}}]}

    intent("effect")
    assert "可能产生费用" in send("ask", "想看看这扇门做出来是什么样").json()["reply"]
    intent("confirm")
    assert "没有改动订单" in send("wrong", "嗯嗯").json()["reply"]
    intent("sheet")
    assert "没有改动订单" in send("negated", "先别给我出线稿").json()["reply"]
    render.assert_not_called()


def test_slow_effect_can_be_retrieved_without_another_call(preview, monkeypatch):
    send, render, _, _ = preview
    monkeypatch.setattr(effect, "WAIT_SECONDS", 0)
    send("offer", "生成效果图")
    assert "查看效果图" in send("go", "确认").json()["reply"]
    assert send("check", "效果图好了吗？").headers["content-type"] == "image/jpeg"
    render.assert_called_once()


def test_effect_revoked_during_paid_call(preview):
    send, render, _, _ = preview
    send("offer", "生成效果图")
    render.side_effect = lambda _: wx.unbind({"uid": "A"}) or render.return_value
    assert send("go", "确认生成效果图").status_code == 409
    render.assert_called_once()


def test_effect_provider_failure_is_not_retried(preview):
    send, render, _, _ = preview
    render.side_effect = service.ProviderError("upstream private error")
    send("offer", "生成效果图")
    reply = send("go", "确认生成效果图").json()["reply"]
    assert "失败" in reply and "private" not in reply
    assert "失败" in send("get", "查看效果图").json()["reply"]
    render.assert_called_once()


def test_optional_ask_once_keep_answers_and_new_requirements(setup):
    client, _, model, send = setup
    send("0", client.post(PATH + "/code").json()["command"])
    text = "李老板，无内包套，无立柱，不要气窗，墙厚240"
    answer(model, text, dhdw="李老板", has_inner=False, has_pillar=False, sel_qc="无", qh="240")
    result = send("1", text).json()["reply"].split("选填项（只问一次")[1]
    assert "交货日期" in result and "拉手尺寸" in result
    assert not any(key in result for key in ("墙厚", "立柱", "内包套", "气窗"))
    text = "改成子母门，改成要内包套，材料厚度1.0mm，颜色待定"
    answer(model, text, door_type="子母门", has_inner=True, material="1.0mm", ys="待定")
    result = send("2", text).json()["reply"]
    assert "内包套宽" in result and "内包套款式" in result and "母门单扇宽" in result
    assert "颜色" in result and "1.0mm" in result and "交货日期" not in result
    text = "墙厚不用改，2号色"
    answer(model, text, qh="不用改", ys="2号色")
    result = send("3", text).json()["reply"]
    assert "内包套宽" in result and "必填项已齐" not in result and "选填项" not in result
    assert "墙厚" not in result
    item = client.get(PATH + "/drafts").json()["items"][0]
    draft = client.get(PATH + "/drafts/" + item["id"]).json()
    values = {f["key"]: f["value"] for f in draft["fields"]}
    assert values["qh"] == "240" and values["material"] == "1.0mm"
    assert not (values.keys() & {"handle_size", "dhrq", "lock_core_height", "mother_door_width"})
    send("5", "新单")
    answer(model, "陈老板", dhdw="陈老板")
    assert "交货日期" in send("6", "陈老板").json()["reply"]


def test_optional_only_does_not_block_review(setup):
    client, _, model, send = setup
    send("0", client.post(PATH + "/code").json()["command"])
    text = "陈老板，红色牌匾1樘，宽900高600"
    answer(model, text, dhdw="陈老板", product_name="牌匾", ys="红色", sl="1", dw=900, dh=600)
    reply = send("1", text).json()["reply"]
    assert "必填项已齐" in reply and "交货日期" in reply and "拉手" not in reply
    assert client.get(PATH + "/drafts").json()["items"][0]["question"] == ""
    assert "交货日期" not in send("2", "查看草稿").json()["reply"]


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
        report = wx.review([{"key": k, "value": v} for k, v in patch.items()], [])
        return report.required + report.note

    plaque = ask(product_name="牌匾", dw=900, sl="1 樘")
    assert "高度" in plaque and "颜色" in plaque and "订货单位" in plaque
    assert not any(k in plaque for k in ("宽度", "门型", "包套", "拉手", "指纹锁", "数量", "产品名称"))
    door = ask(light_w=900, has_outer=False, has_inner=True, sel_qc="玻璃", sel_kx="右开")
    assert all(k in door for k in ("见光高", "内包套宽", "内包套款式", "气窗高", "内外开向"))
    assert not any(k in door for k in ("门框总宽", "门框总高", "外包套", "左右开向", "见光宽", "压框建议"))
    invalid = ask(dw=12, dh=18, has_outer=False, has_inner=False)
    assert "宽度异常" in invalid and "高度异常" in invalid and "颜色" in invalid
    assert "包套" not in invalid
    four = ask(door_type="四开门", handle_size="不正确", has_outer=False)
    assert "中门宽" in four and "母门单扇宽" not in four and four.count("拉手尺寸") == 1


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
