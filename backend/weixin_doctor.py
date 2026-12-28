"""Read-only Weixin diagnostics. Only --probe sends a synthetic request to the configured model."""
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
    return configured and matched and brain.enabled() and intake.enabled()


async def probe():
    # Never run the returned action, access the live catalog, or print provider output.
    body = Intake(text="沿用刚才那份正面效果图订单，这版用7号色配长拉手，其他照旧。")
    draft = intake.empty_draft()
    draft.update(erpVersion="synthetic", fields=[{"key":"dhdw","value":"虚构测试客户"}, {"key":"ys","value":"2号色"}])
    render = {"previousMode":"front", "followingImage":True}
    context = brain.model_context([], [], "shared")
    try:
        result = await asyncio.wait_for(intake.understand(body, draft, render=render, agent=context), timeout=18)
        if "inspect" in result or "steps" in result:
            print("模型已响应，但请求查询或分步。自检不会执行工具，未验证方案。")
            return False
        parsed = brain.normalize_decision(body.text, result, render, "shared")
        tool = agent.Tool.model_validate(parsed.get("tool"))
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
    ok = (tool.name == "render" and tool.layout in {"inherit","front"} and not tool.colorSample
          and not tool.referenceParts and tool.target == agent.Reference()
          and tool.appearance == {"ys":"7号色", "zmls":"长拉手"})
    print("模拟对话：" + ("通过，保留版式并识别两项临时外观" if ok else "接口已响应，但方案解析不完整"))
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true", help="用虚构资料调用一次对话模型，可能产生文本费用")
    args = parser.parse_args()
    ready = local_checks()
    if ready and args.probe:
        ready = asyncio.run(probe())
    raise SystemExit(0 if ready else 1)
