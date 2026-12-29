"""Read-only Weixin diagnostics. Only explicit probes send synthetic text to the configured model."""
import argparse
import asyncio
import json
import re
import subprocess

from fastapi import HTTPException

import weixin_agent as agent
import weixin_brain as brain
import weixin_intake as intake
import weixin_materials as materials
import weixin_quote as pricing
from door_intake import Intake, InvalidDecision, ai_config_db


def local_checks():
    config = ai_config_db.get()
    configured = all(str(config.get(k) or "").strip() for k in ("baseUrl", "model", "apiKey"))
    print("微信接单：" + ("已配置" if intake.enabled() else "未配置接入令牌"))
    print("消息路由：" + ("AI 主导" if brain.enabled() else "旧版规则优先，请检查 WEIXIN_AGENT_MODE"))
    print("对话配置：" + ("必需项齐全" if configured else "缺少接口地址、模型或密钥"))
    sample = {"form":{"ys":"2.5号色"}, "sides":["front"],
              "assets":[{"category":"颜色","id":"sample","name":"2.5"}]}
    try:
        result = subprocess.run(["node", str(materials.RULES)], input=json.dumps(sample), encoding="utf8",
                                timeout=8, check=True, capture_output=True)
        matched = json.loads(result.stdout)["front"][0]["ids"] == ["sample"]
    except (OSError, ValueError, IndexError, KeyError, subprocess.SubprocessError):
        matched = False
    print("模拟色板匹配：" + ("通过" if matched else "失败，请检查规则构建和 Node 环境"))
    prices = (pricing.rate_answer("一千六百五一平") == pricing.rate_answer("1650") == 1650
              and pricing.rate_answer("宽1650高2200") is None)
    print("单价与尺寸区分：" + ("通过" if prices else "失败"))
    return configured and matched and prices and brain.enabled() and intake.enabled()


async def simulate(text, check, *, turns=(), render=None, awaiting=""):
    # No live order lookup, tool execution, generated image or raw provider output.
    body = Intake(text=text)
    draft = intake.empty_draft()
    draft.update(erpVersion="synthetic", fields=[{"key":"dhdw","value":"虚构测试客户"}, {"key":"ys","value":"2号色"}])
    context = brain.model_context(list(turns), [], "shared", awaiting=awaiting)
    try:
        result = await asyncio.wait_for(intake.understand(body, draft, render=render, agent=context), timeout=18)
        if "inspect" in result:
            print("模型请求查询，自检不读取业务数据，未验证后续步骤。")
            return False
        if "steps" in result:
            tools = [step.tool for step in brain.parts(text, result["steps"])]
        else:
            parsed = brain.normalize_decision(body.text, result, render, "shared")
            tools = [agent.Tool.model_validate(parsed.get("tool"))]
        return check(tools)
    except (InvalidDecision, ValueError):
        print("对话接口有响应，但返回的结构或工具参数不合规。")
        return False
    except HTTPException as exc:
        code = re.match(r"模型服务返回 (\d{3})", str(exc.detail))
        print("对话接口失败，状态码：" + (code[1] if code else str(exc.status_code)))
        return False
    except (asyncio.TimeoutError, OSError):
        print("对话接口超时或无法连接。")
        return False


async def probe():
    def complete(tools):
        tool = tools[0]
        return (len(tools) == 1 and tool.name == "render" and tool.layout in {"inherit","front"}
                and not tool.colorSample and not tool.referenceParts and tool.target == agent.Reference()
                and tool.appearance == {"ys":"7号色", "zmls":"长拉手"})

    ok = await simulate("沿用刚才那份正面效果图订单，这版用7号色配长拉手，其他照旧。", complete,
                        render={"previousMode":"front", "followingImage":True})
    print("模拟对话：" + ("通过，保留版式并识别两项临时外观" if ok else "接口已响应，但方案解析不完整"))
    return ok


async def scenarios():
    cases = [
        ("接着改图", "再柔和一点，其他不要动。",
         [{"question":"给正面做一张效果图", "answer":"正面效果图已发出。"}],
         {"previousMode":"front", "followingImage":True}, "",
         lambda tools: len(tools) == 1 and tools[0].name == "edit" and tools[0].target == agent.Reference()),
        ("报价中插问", "先不报价，哑光和亮光哪个更耐看？",
         [{"question":"这樘报个价", "answer":"门体每平方米报多少钱？"}], None, "unitPrice",
         lambda tools: len(tools) == 1 and tools[0].name == "chat" and bool(tools[0].answer.strip())),
        ("多客户拆分", "给测试甲每平1650报价，测试乙出线稿", [], None, "",
         lambda tools: [(t.name, t.target.customer, t.unitPrice) for t in tools]
         == [("price", "测试甲", 1650), ("sheet", "测试乙", None)]),
    ]
    passed = True
    for label, text, history, render, awaiting, check in cases:
        ok = await simulate(text, check, turns=history, render=render, awaiting=awaiting)
        print(label + ("：通过" if ok else "：未通过或需查询，未执行业务"))
        passed = passed and ok
    return passed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    probes = parser.add_mutually_exclusive_group()
    probes.add_argument("--probe", action="store_true", help="用虚构资料调用一次对话模型，可能产生文本费用")
    probes.add_argument("--scenarios", action="store_true", help="用虚构对话检查三类决策，可能产生三次文本费用")
    args = parser.parse_args()
    ready = local_checks()
    if ready and args.probe:
        ready = asyncio.run(probe())
    elif ready and args.scenarios:
        ready = asyncio.run(scenarios())
    raise SystemExit(0 if ready else 1)
