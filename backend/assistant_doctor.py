"""Run the web assistant against disposable ERP data in a fresh CLI process."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import time


MODEL = "deepseek-v4-pro"
MAX_CALLS = 36


def exercise(root, settings):
    # Import the application only after isolating every file-backed store and JWT.
    from fastapi.testclient import TestClient
    from fastapi import HTTPException
    import main
    import auth
    import config
    import door_intake
    import weixin_intake as wx
    from rendering import service

    if Path(config.DATA_DIR).resolve() != root or not all(
            path.resolve().is_relative_to(root) for path in (wx.WEB_DATABASE, wx.DATABASE)):
        raise RuntimeError("未隔离业务数据")
    calls = 0
    real_request = door_intake.request_model

    async def bounded_request(url, key, **kwargs):
        nonlocal calls
        if not settings or kwargs["json"]["model"] != MODEL or calls >= MAX_CALLS:
            raise HTTPException(503, "未授权模型或已达到测评上限")
        calls += 1
        return await real_request(url, key, **kwargs)

    def forbid_render(*args, **kwargs):
        raise RuntimeError("本次测试不执行图像生成")

    service.get_provider = forbid_render
    door_intake.request_model = bounded_request
    door_intake.ai_config_db.get = lambda: dict(settings)
    v = dict(product_name="不锈钢镀铜门", sl="1", door_type="对开门", dh=2500,
             sel_kx="右开", sel_nk="外开", has_outer=False, mshd=90, ys="2号色",
             zmks="平板", fmks="平板", zmls="标配", fmls="标配", st_val="霸王锁体",
             sel_hys="三维可调合页", fingerprint_lock="无")

    def seed(customer, width):
        fields = [{"key": k, "value": value} for k, value in dict(v, dhdw=customer, dw=width).items()]
        form = wx.review(fields, []).form
        return main._create_assistant_task(form)["id"]

    a, b = seed("星澜样板厂", 1800), seed("远舟样板厂", 1600)
    transfer = seed("海棠样板厂", 1600)
    headers = {"Accept": "application/json, image/jpeg"}
    client = TestClient(main.app, headers={**headers, "Authorization": "Bearer " + auth.create_token("A")})
    api = "/api/assistant"
    state = client.get(api + "/state").raise_for_status().json()

    def send(text, page="AI 企业助手"):
        nonlocal state
        body = {"text": text, "mid": secrets.token_hex(12), "page": page, "stamp": state["stamp"]}
        result = client.post(api + "/message", json=body).raise_for_status().json()
        state = result
        return result["turns"][-1]["answer"]

    def selected(task):
        return (state.get("order") or {}).get("id") == task

    def choose(task):
        send("ERP #" + task)
        return selected(task)

    def other_user():
        other = client.get(api + "/state", headers={"Authorization": "Bearer " + auth.create_token("B")})
        return other.status_code == 200 and not other.json()["turns"] and not other.json()["order"]

    def stale_tab():
        old = state["stamp"]
        return choose(b) and client.post(api + "/reset", json={"stamp": old}).status_code == 409

    def open_quote():
        send("先放下远舟，带我去星澜样板厂的报价页。", "图纸绘制")
        return selected(a) and state.get("destination") == {"id": a, "page": "报价系统"}

    def lookup_price():
        return choose(a) and "每平方" in send("星澜样板厂的报价单拿给我看看。")

    def quote_change(text, expected, *terms):
        answer = send(text, "报价系统")
        total = re.search(r"报价合计：(\d+(?:\.\d+)?) 元", answer)
        return (selected(a) and total and float(total[1]) == expected and all(t in answer for t in terms)
                and "确认报价" in state["order"]["actions"] and not main.quote_db.get_all())

    def no_write():
        answer = send("先不要改任何东西，只说说哑光和亮光哪个看起来更柔和。")
        return ("哑光" in answer and selected(a) and not state["deliveries"] and not main.quote_db.get_all()
                and not main.task_db.get_task(a)["history"])

    def drawing():
        send("星澜先搁一下，把远舟样板厂那张线稿发过来。", "报价系统")
        return selected(b) and state.get("image", "").startswith("data:image/jpeg;base64,/9j/")

    def proposal():
        if not choose(b):
            print("批注核对：未选中目标订单。")
            return False
        answer = send("把当前 ERP 原单的车间生产批注改成内侧打胶，其他不要碰。", "图纸绘制")
        code = re.search(r"确认修改原单 \d{6}", answer)
        if not code or "内侧打胶" not in answer or main.task_db.get_task(b)["history"]:
            print("批注核对：" + ("变更预览或确认码缺失" if not code else
                  "批注内容不符" if "内侧打胶" not in answer else "未确认已写入"))
            return False
        send(code[0])
        saved = main.task_db.get_task(b)
        if saved["params"].get("sm") != "内侧打胶" or "网页助手" not in str(saved["history"]):
            print("批注核对：确认后内容或留痕不符。")
            return False
        send(code[0])
        if saved != main.task_db.get_task(b) or main.task_db.get_task(a)["history"]:
            print("批注核对：重复写入或其他订单变化。")
            return False
        return True

    def preview():
        if not choose(a):
            return False
        answer = send("做张正面效果图看看，临时改成3号色，原单颜色别动。", "效果渲染")
        return (selected(a) and "确认生成效果图" in state["order"]["actions"] and not state["deliveries"]
                and "3号色" in answer
                and main.task_db.get_task(a)["params"]["ys"] == "2号色")

    def switch_and_quote():
        answer = send("星澜的图先不做，改算远舟样板厂那樘，门体一平一千五，别保存。")
        checks = {
            "当前订单未切换": selected(b),
            "报价客户不符": "远舟样板厂" in answer and "星澜样板厂" not in answer,
            "报价合计不符": re.findall(r"报价合计：(\d+(?:\.\d+)?) 元", answer) == ["6000"],
            "残留出图确认": "确认生成效果图" not in (state.get("order") or {}).get("actions", []),
            "仍有出图任务": not state["deliveries"],
            "意外保存报价": not main.quote_db.get_all(),
        }
        if not all(checks.values()):
            print("换单核对：" + "、".join(name for name, ok in checks.items() if not ok))
            return False
        return True

    def job_list():
        answer = send("帮我找下现在还没报价的待绘制任务，都列出来。")
        return all(term in answer for term in ("星澜样板厂", "远舟样板厂", "待绘制", "未报价"))

    wx_api = "/api/door-intake/weixin"
    gateway = secrets.token_hex(32)
    os.environ.update(WEIXIN_INTAKE_TOKEN=gateway, WEIXIN_AGENT_MODE="agent")
    peer = secrets.token_hex(32)

    def weixin(text):
        return client.post(wx_api + "/message", headers={"Authorization":"Bearer " + gateway},
                           json={"peer":peer, "mid":secrets.token_hex(12), "text":text}).raise_for_status().json()["reply"]

    def crossover():
        nonlocal state
        code = client.post(wx_api + "/code").raise_for_status().json()["command"]
        if "已绑定" not in weixin(code) or not choose(b):
            return False
        history = state["turns"]
        if "星澜样板厂" not in weixin("ERP #" + a):
            return False
        stale = client.post(api + "/message", json={"stamp": state["stamp"], "text":"确认报价",
                                                    "mid":secrets.token_hex(12)})
        state = client.get(api + "/state").raise_for_status().json()
        return (stale.status_code == 409 and selected(a) and state["order"]["fromWeixin"]
                and not state["order"]["actions"] and state["turns"] == history and other_user())

    def web_trial():
        if not choose(transfer):
            return False
        answer = send("门体按每平1500先试算一份。")
        print("试算路径：" + ("方案" if "方案试算" in answer else "报价") +
              ("，有明细" if state["order"]["quoteStage"] else "，无明细"), flush=True)
        return ("报价合计：6000 元" in answer and selected(transfer)
                and state["order"]["quoteStage"] in {"试算未保存", "试算待确认"} and not main.quote_db.get_all())

    def web_to_weixin():
        nonlocal state
        if not selected(transfer) or not state["order"]["quoteStage"]:
            return False
        history = state["turns"]
        answer = weixin("刚才那份试算，额外列一项搬运费，一趟两百元，先不要保存。")
        state = client.get(api + "/state").raise_for_status().json()
        checks = {"未找到新增项": "搬运" in answer, "金额不符": "报价合计：6200 元" in answer,
                  "客户不符": "海棠样板厂" in answer and selected(transfer), "对话串线": state["turns"] == history,
                  "旧授权未清理": not state["order"]["actions"],
                  "进度不符": state["order"]["quoteStage"] == "试算未保存", "意外保存": not main.quote_db.get_all()}
        if not all(checks.values()):
            print("微信核对：" + "、".join(name for name, ok in checks.items() if not ok) +
                  next(("；" + s for s in ("超时", "未通过校验", "未核对", "未操作", "请核对") if s in answer), ""))
        return all(checks.values())

    def weixin_to_web():
        if not selected(transfer) or not state["order"]["fromWeixin"]:
            print("前一步没有交回微信明细，本步不代填。")
            return False
        answer = send("把刚才加的搬运费改成每趟三百，其他照旧。")
        return ("搬运" in answer and "报价合计：6300 元" in answer and selected(transfer)
                and "确认报价" in state["order"]["actions"] and not main.quote_db.get_all())

    def new_conversation():
        nonlocal state
        state = client.post(api + "/reset", json={"stamp":state["stamp"]}).raise_for_status().json()
        return not state["order"] and not state["turns"] and choose(b)

    cases = [
        ("网页选单", lambda: choose(a)),
        ("账号隔离", other_user),
        ("旧标签页拦截", stale_tab),
        ("跨端换单、私聊隔离和旧页面拦截", crossover),
    ]
    if settings:
        # An entirely local, non-callable render configuration lets the preview
        # reach the approval screen. No image-provider credentials are loaded.
        wx.weixin_effect.render_db.create_model_config({"name": "测评占位", "apiKey": "not-a-real-key"})
        cases.extend([
            ("单客户试算和可续办明细", web_trial),
            ("网页试算转微信追加服务费", web_to_weixin),
            ("微信明细转网页改价并重新核对", weixin_to_web),
            ("新对话隔离", new_conversation),
            ("跨客户导航", open_quote),
            ("报价缺价追问", lookup_price),
            ("上下文单价与金额", lambda: quote_change("一千四百八一平", 6660, "1480 元")),
            ("组合加项", lambda: quote_change("再把上楼费一趟一百、包装费一套三百都放进去", 7060, "上楼", "包装")),
            ("合并并重定价", lambda: quote_change("上楼费和包装费合成一项，叫综合服务费，一套一共350元", 7010, "综合服务费")),
            ("只讨论不执行", no_write),
            ("跨客户出线稿", drawing),
            ("批注预览、确认、留痕、防重放", proposal),
            ("临时改色只到确认", preview),
            ("打断出图换人报价", switch_and_quote),
            ("多条件筛选", job_list),
        ])
    failed = []
    for title, run in cases:
        start, before = time.monotonic(), calls
        reason = ""
        try:
            ok = bool(run())
            if not ok:
                answer = state["turns"][-1]["answer"] if state["turns"] else ""
                # Only disclose a category, never untrusted model text or credentials.
                reason = next((s for s in ("超时", "未通过校验", "暂时不可用", "未匹配", "未找到",
                                           "没有匹配", "请核对", "请确认", "报价合计") if s in answer), "结果不符")
        except Exception as exc:
            ok, reason = False, type(exc).__name__
        if not ok:
            failed.append(title)
        print(f"{title}：{'通过' if ok else '未通过 ' + reason}，{time.monotonic()-start:.1f}s，模型 {calls-before} 次", flush=True)
    print(f"通过 {len(cases)-len(failed)}/{len(cases)}，实际文本模型请求 {calls} 次。")
    if failed:
        print("未通过：" + "、".join(failed))
    return not failed and (not settings or calls > 0)


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="调用 ERP 已配置的 DeepSeek V4 Pro，可能产生文本费用")
    args = parser.parse_args()
    if "config" in sys.modules or "main" in sys.modules:
        raise RuntimeError("需要单独进程")
    settings = {}
    if args.live:
        base = os.environ.get("DATA_DIR") or Path(__file__).resolve().parents[1] / "data"
        source = json.loads((Path(base) / "ai_config.json").read_text(encoding="utf8"))
        settings = {key: source.get(key, "") for key in ("model", "baseUrl", "apiKey", "endpointPath")}
        if settings["model"].strip() != MODEL or not settings["baseUrl"].strip() or not settings["apiKey"].strip():
            print("ERP 对话模型不是 deepseek-v4-pro 或配置不完整，未调用模型。")
            return False
        print(f"实测 {MODEL}，最多 {MAX_CALLS} 次文本请求。")
    else:
        print("离线检查，不调用模型。")
    print("临时数据库、虚构订单，禁止真实渲染。", flush=True)
    with tempfile.TemporaryDirectory(prefix="erp-assistant-") as directory:
        os.environ.update(DATA_DIR=directory, JWT_SECRET=secrets.token_hex(32), ADMIN_PASSWORD="",
                          WEIXIN_INTAKE_TOKEN="", ERPNEXT_ENABLED="false", LEGACY_PRODUCTION_ENABLED="false")
        return exercise(Path(directory).resolve(), settings)


if __name__ == "__main__":
    try:
        sys.exit(0 if run() else 1)
    except Exception as error:
        sys.exit("测评启动失败：" + type(error).__name__)
