"""Read-only Weixin diagnostics. Only explicit probes send synthetic text to the configured model."""
import argparse
import asyncio
import json
import re
import subprocess
import time
from functools import partial

from fastapi import HTTPException

import weixin_agent as agent
import weixin_brain as brain
import weixin_intake as intake
import weixin_materials as materials
import weixin_quote as pricing
from weixin_tools import DesignSession, Order, ToolError
from ai_routing import model_header_ms, model_session, weixin_config, weixin_options
from door_intake import Intake, InvalidDecision, ai_config_db


def local_checks():
    saved = ai_config_db.get()
    config = weixin_config(saved)
    configured = all(str(config.get(k) or "").strip() for k in ("baseUrl", "model", "apiKey"))
    print("微信接单：" + ("已配置" if intake.enabled() else "未配置接入令牌"))
    print("消息路由：" + ("AI 主导" if brain.enabled() else "旧版规则优先，请检查 WEIXIN_AGENT_MODE"))
    print("对话配置：" + ("必需项齐全" if configured else "缺少接口地址、模型或密钥"))
    model = config.get("model", "").strip()
    source = "独立配置" if saved.get("weixinMode") == "custom" else "跟随 ERP 对话"
    mode = weixin_options(config).get("thinking", {}).get("type")
    label = {"enabled": "开启", "disabled": "关闭"}.get(mode, "服务商默认")
    name = model if re.fullmatch(r"[\w./:-]{1,100}", model) and not model.startswith("sk-") else "请在 ERP 查看"
    print(f"微信对话：{name}（{source}，思考模式：{label}）")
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


async def simulate(text, check, *, turns=(), render=None, awaiting="", quote=None, last_tasks=None,
                   report=print, fail_fast=False, repairs=None, unfinished=None):
    # No live order lookup, tool execution, generated image or raw provider output.
    body = Intake(text=text)
    draft = intake.empty_draft()
    draft.update(erpVersion="synthetic", fields=[{"key":"dhdw","value":"虚构测试客户"}, {"key":"ys","value":"2号色"}])
    context = brain.model_context(list(turns), [], "shared", has_quote=bool(quote), awaiting=awaiting)
    if last_tasks:
        context["lastTasks"] = last_tasks
    if unfinished:
        context["unfinished"] = unfinished
    try:
        # Only structural feedback goes to the model. Never retry a wrong choice using the answer key.
        batch = False
        for attempt in range(2):
            try:
                result = await asyncio.wait_for(intake.understand(body, draft, render=render, agent=context, quote=quote),
                                                timeout=brain.MODEL_TIMEOUT)
                if "inspect" in result:
                    report("模型请求查询，自检不读取业务数据，未验证后续步骤。")
                    return False
                if "steps" in result:
                    batch = True
                    try:
                        tools = [step.tool for step in brain.parts(text, result["steps"])]
                    except (ValueError, InvalidDecision) as exc:
                        raise InvalidDecision(brain.batch_feedback(exc)) from None
                elif batch:
                    report("多任务重答未返回完整步骤。")
                    return False
                elif result.get("tool") == {"name":"intake"}:
                    report("模型选择了开单或补录流程，不是本题所需的业务工具。")
                    return False
                else:
                    parsed = brain.normalize_decision(body.text, result, render, "shared")
                    if "tool" not in parsed:
                        report("模型仅返回了表单或字段，未选择业务工具。")
                        return False
                    tools = [agent.Tool.model_validate(parsed["tool"])]
                break
            except InvalidDecision as exc:
                report(("重答" if attempt else "首答") + "校验：" + exc.detail)
                if repairs is None or attempt:
                    return False
                repairs.append(True)
                context["observations"].append({"error":exc.detail})
                context["readsRemaining"] -= 1
        ok = check(tools)
        if not ok:
            report("返回工具：" + "、".join(t.name for t in tools) + "；操作或参数与测评要求不符。")
        return ok
    except ValueError:
        report("工具返回后，业务参数未通过本地校验。")
        return False
    except HTTPException as exc:
        code = re.match(r"模型服务返回 (\d{3})", str(exc.detail))
        status = int(code[1]) if code else exc.status_code
        error = f"对话接口失败，状态码：{status}"
    except asyncio.TimeoutError:
        status = 504
        error = f"对话接口超时（单次限时 {brain.MODEL_TIMEOUT} 秒）"
    except OSError:
        status = 502
        error = "对话接口无法连接"
    if fail_fast:
        failure = HTTPException(502, error)
        failure.transient = status in {408, 500, 502, 503, 504}
        raise failure
    report(error)
    return False


async def probe(report=print):
    def complete(tools):
        tool = tools[0]
        return (len(tools) == 1 and tool.name == "render" and tool.layout in {"inherit","front"}
                and not tool.colorSample and not tool.referenceParts and tool.target == agent.Reference()
                and tool.appearance == {"ys":"7号色", "zmls":"长拉手"})

    ok = await simulate("沿用刚才那份正面效果图订单，这版用7号色配长拉手，其他照旧。", complete,
                        render={"previousMode":"front", "followingImage":True}, report=report)
    report("模拟对话：" + ("通过，保留版式并识别两项临时外观" if ok else "未通过，请检查接口或模型决策"))
    return ok


def quote_cases():
    # Ground each proposal against a fresh, disposable quote, just as in the live editor.
    rows = [[1, "门体", "m2", None, 1600], [2, "隔音条", "套", 1, 220], [3, "上楼", "趟", 1, 130]]
    quote = {"doors": 1, "mode": "outerArea", "rows": rows}
    base = [(name, unit, qty, price) for _, name, unit, qty, price in rows]

    def verify(text, tools, expected):
        if len(tools) != 1 or tools[0].target != agent.Reference():
            return False
        tool = tools[0]
        if expected is None:
            return tool.name == "clarify" and tool.about == "quote_edit" and bool(tool.answer.strip())
        if tool.name != "quote_edit" or any(edit.op not in {"set", "remove", "add"} for edit in tool.edits):
            return False
        group = {"items": [dict(productName=name, unit=unit, quantity=qty, unitPrice=price,
                                pricingRole="mainDoor" if i == 1 else "") for i, name, unit, qty, price in rows]}
        revision = pricing.Revision(text, tool.edits, semantic=True, visible_rows=tuple(r[1] for r in rows))
        pricing.apply_changes({"doorGroups":[group]}, pricing.resolve_edits(revision, group["items"]))
        return [(r["productName"], r["unit"], r["quantity"], r["unitPrice"]) for r in group["items"]] == expected

    cases = [
        ("口语追加", "对了，别漏掉防撞条，三百一套。", base + [("防撞条","套",1,300)]),
        ("组合修改", "隔音条不要了，上楼就收一百吧。", [base[0], ("上楼","趟",1,100)]),
        ("按位置指代", "最后那个按两趟算，单价不变。", base[:2] + [("上楼","趟",2,130)]),
        ("缺价追问", "额外的吊装费也给我放进去。", None),
    ]
    for label, text, expected in cases:
        check = partial(verify, text, expected=expected)
        yield label, partial(simulate, text, check, quote=quote,
                             turns=[{"question":"这单给个报价", "answer":"门体、隔音条、上楼共三项，等你核对。"}])


def scenario_cases(extended=True):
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
    if extended:
        cases.extend([
            ("中断后续答", "门的价就按一千四百八一平吧。",
             [{"question":"这单帮我算一下", "answer":"门体每平方米报多少钱？"},
              {"question":"这种颜色耐看吗", "answer":"哑光更柔和。"}], None, "unitPrice",
             lambda tools: len(tools) == 1 and tools[0].name == "price" and tools[0].unitPrice == 1480
             and tools[0].target == agent.Reference()),
            ("只讨论不改图", "先别做图，只聊一下，换成窄边会不会显得更高？",
             [{"question":"帮我做张图", "answer":"正面效果图已发出。"}],
             {"previousMode":"front", "followingImage":True}, "",
             lambda tools: len(tools) == 1 and tools[0].name == "chat" and bool(tools[0].answer.strip())),
        ])
    for label, text, history, render, awaiting, check in cases:
        yield label, partial(simulate, text, check, turns=history, render=render, awaiting=awaiting)
    if extended:
        yield from quote_cases()


async def workflow_scenarios():
    """Synthetic routing checks only. Never read or execute a real customer's workflow."""
    samples = [
        ("中断进度", "帮我盘一下还有哪些报价做了一半没弄完",
         lambda t: t.name == "unfinished" and t.target == agent.Reference()),
        ("隔天续办", "接上昨天没保存的试算，重新给我过目",
         lambda t: t.name == "resume" and t.target == agent.Reference(day="昨天") and t.unitPrice is None),
        ("只审不办", "把当前这单图纸和报价一起核查一下，有问题告诉我就行，不用出图也不要报价",
         lambda t: t.name == "review" and t.query is None and t.target == agent.Reference() and not t.prepare),
        ("筛选后出稿", "查待修改的单子，帮我审一遍，没问题的准备线稿",
         lambda t: t.name == "review" and t.query and t.query.status == ["待修改"] and t.prepare == ["sheet"]),
        ("审单后试算", "这张先帮我把把关，没毛病再准备线稿和报价，统一每平1500",
         lambda t: t.name == "review" and t.query is None and t.target == agent.Reference()
         and set(t.prepare) == {"price", "sheet"} and t.unitPrice == 1500),
    ]
    passed = 0
    for label, text, check in samples:
        ok = await simulate(text, lambda tools: len(tools) == 1 and bool(check(tools[0])),
                            unfinished={"count": 2, "current": ""})
        passed += int(ok)
        print(label + ("：通过" if ok else "：未通过或需额外查询"))
    print(f"虚构流程决策通过 {passed}/{len(samples)}，未执行 ERP 操作。")
    return passed == len(samples)


async def scenarios(extended=False):
    passed = True
    for label, run in scenario_cases(extended):
        ok = await run()
        print(label + ("：通过" if ok else "：未通过或需查询，未执行业务"))
        passed = passed and ok
    return passed


def check_trial_delivery(outputs, report):
    """Check the fixture after planning, without revealing the expected outputs to the model."""
    rates = {1800: 6480, 1900: 6840}
    estimates, drawings, problems = {}, [], []
    for version, kind in outputs:
        width = version.form["dw"]
        if version.form["dh"] != 2400 or set(version.changes()) - {"dw"}:
            problems.append("改动了宽度以外的参数")
        if kind == "estimate":
            if width in estimates:
                problems.append("重复交付同一宽度的试算")
            estimates[width] = version.total
        elif kind == "dxf":
            drawings.append(width)
        else:
            problems.append("参数摘要不能替代试算或图纸")
    report(f"交付清单：试算 {len(estimates)} 版，DXF {len(drawings)} 份，图纸宽度 {drawings or '无'}。")
    for width, amount in rates.items():
        if width not in estimates:
            problems.append(f"未交付 {width} mm 试算")
        elif estimates[width] != amount:
            problems.append(f"{width} mm 的试算金额不符")
    if set(estimates) - rates.keys():
        problems.append("交付了额外规格的试算")
    if len(drawings) != 1:
        problems.append("应只交付一份 DXF")
    if not problems:
        delta = estimates[1900] - estimates[1800]
        expected = 1900 if delta <= 400 else 1800
        if drawings[0] != expected:
            problems.append(f"按差额 {delta} 元应选 {expected} mm，实际选了 {drawings[0]} mm")
    if problems:
        report("多步试算未通过：" + "；".join(dict.fromkeys(problems)) + "。未执行实际业务。")
        return False
    report(f"多步试算通过：两版差额 {delta} 元，选择 {expected} mm DXF。未实际出图或保存。")
    return True


@model_session()
async def workbench_probe(report=print):
    """Closed fixture: no database, stock catalog, renderer, approvals or message transport."""
    fields = dict(dhdw="虚构测试客户", product_name="不锈钢镀铜门", sl="1", door_type="对开门",
                  dw=1800, dh=2400, sel_kx="右开", sel_nk="外开", has_outer=False, mshd=90,
                  ys="2号色", zmks="平板", fmks="平板", zmls="标配", fmls="标配",
                  st_val="霸王锁体", sel_hys="三维可调合页", fingerprint_lock="无")
    text = ("这樘照旧和加宽100毫米的两种都按每平1500分别试算给我。"
            "加宽多花不超过400的话只要加宽版的CAD源文件，否则只要原版源文件。别改原单，别存报价。")
    draft = intake.empty_draft()
    draft.update(fields=[{"key": k, "value": v} for k, v in fields.items()])
    prefix, stage = "", "虚构订单校验"
    started = time.monotonic()
    try:
        active = {"id":"synthetic", "content":json.dumps(draft)}
        base = intake.cad.from_order(active, intake.review_order)

        def current(target):
            # No access to the live customer catalog, including for short-name detection.
            ref = agent.contextual_reference(target, text, active, mentions=())
            if ref != agent.Reference():
                keys = "、".join(ref.model_dump(exclude_defaults=True))
                raise ToolError(f"目标与本次虚构订单不一致（{keys}）。继续当前单请省略 target，不能切换到别的订单。")
            return base

        def order(args):
            form = current(args.target).form
            return {"values": {k: form.get(k) for k in (args.keys or ["door_type", "dw", "dh"]) if k in fields}}

        decision_start = time.monotonic()
        deadline = decision_start + brain.DECISION_BUDGET
        model_seconds = 0
        body = Intake(text=text)
        session = DesignSession(deadline)
        session.register("order", Order, "按 target 读订单，keys 为必需的字段键数组", order)
        session.enable_design(text, current, intake.review,
                              lambda form, rate: pricing.preview(None, form, "", rate, simulation=True, accessories=[]))
        observations = []
        repaired = False
        for i in range(6):
            context = brain.model_context([], observations, "draft", index=i)
            context["readsRemaining"] = 5-i
            session.describe_tools(context)
            prefix = f"第 {i+1} 轮："
            started = time.monotonic()
            stage = "决策总预算"
            window = brain.decision_window(deadline)
            stage = f"对话模型（本轮上限 {window:.1f} 秒）"
            try:
                result = await brain.ask_model(lambda ctx: intake.understand(body, draft, agent=ctx),
                                               context, deadline, i, report)
                elapsed = time.monotonic() - started
                model_seconds += elapsed
                headers = model_header_ms()
                duration = f"模型 {elapsed:.1f} 秒"
                if headers is not None:
                    duration += f"，响应头 {headers} 毫秒"
                prefix = f"第 {i+1} 轮（{duration}）："
                started = time.monotonic()
                stage = "工具执行"
                if "inspect" in result:
                    found = session.execute(result["inspect"])
                    prefix = f"第 {i+1} 轮（{duration}，整组工具 {time.monotonic()-started:.2f} 秒）："
                    observations.extend(found)
                    for item in found:
                        summary = item["request"]["kind"]
                        if "ref" in item:
                            summary += f" {item['ref']} {item['size']}"
                        if "total" in item:
                            summary += f" 合计 {item['total']} 元"
                        report(prefix + summary)
                    continue
                outputs = session.delivery(result)
                if outputs is not None:
                    report(prefix + "deliver")
                    total = time.monotonic() - decision_start
                    report(f"多步决策共 {total:.1f} 秒，模型等待 {model_seconds:.1f} 秒，"
                           f"工具和校验 {total-model_seconds:.2f} 秒。")
                    return check_trial_delivery(outputs, report)
                # A valid but wrong action is a failed decision, not a reason to hint at the answer.
                if "steps" in result:
                    name = "steps"
                elif result.get("tool") == {"name": "intake"}:
                    name = "intake"
                else:
                    parsed = brain.normalize_decision(text, result, None, "draft")
                    if "tool" in parsed:
                        name = agent.Tool.model_validate(parsed["tool"]).name
                    else:
                        name = "、".join(k for k in ("fields", "lookup", "questions", "orderIntent") if parsed.get(k))
                trials = sum("total" in item for item in observations)
                report(prefix + f"多步试算未通过：模型选择了 {name}，已完成 {trials} 次试算，"
                       "没有提交交付清单。未执行实际业务。")
                return False
            except (ToolError, InvalidDecision) as exc:
                if stage != "工具执行":
                    model_seconds += time.monotonic() - started
                    prefix = f"第 {i+1} 轮（模型 {time.monotonic()-started:.1f} 秒）："
                detail = exc.detail if isinstance(exc, InvalidDecision) else str(exc)
                report(prefix + ("模型结构不合规：" if isinstance(exc, InvalidDecision) else "") + detail)
                if repaired or i == 5:
                    report("多步试算未通过：工具校验未通过，未执行实际业务。")
                    return False
                repaired = True
                observations.append({"error": detail})
    except asyncio.TimeoutError:
        if stage.startswith("对话模型"):
            headers = model_header_ms()
            stage += "未收到响应头，等待" if headers is None else f"已在 {headers} 毫秒收到响应头，等待完整结果"
        report(f"{prefix}多步试算未完成：{stage}超时，耗时 {time.monotonic()-started:.1f} 秒，"
               f"整次决策预算 {brain.DECISION_BUDGET} 秒。未执行实际业务。")
        return False
    except OSError:
        report(f"{prefix}多步试算未完成：{stage}连接或读写失败，耗时 {time.monotonic()-started:.1f} 秒。")
        return False
    except HTTPException as exc:
        upstream = re.match(r"模型服务返回 (\d{3})", str(exc.detail))
        code = int(upstream[1]) if upstream else exc.status_code
        report(f"{prefix}多步试算未完成：{stage}返回状态 {code}，耗时 {time.monotonic()-started:.1f} 秒。")
        return False
    except ValueError:
        report(f"{prefix}多步试算未通过：{stage}重复查询或参数校验失败，未执行实际业务。")
        return False
    report("多步试算未通过：已用完 6 轮模型决策，仍未交付。未执行实际业务。")
    return False


def case_ids(value):
    result = {}
    for part in value.split(","):
        match = re.fullmatch(r"([0-9]{1,3})(?:-([0-9]{1,3}))?", part.strip())
        if not match or not 1 <= int(match[1]) <= int(match[2] or match[1]) <= 200:
            raise argparse.ArgumentTypeError("请填写 1 到 200 之间的编号或范围，如 2,5,11-20")
        result.update(dict.fromkeys(range(int(match[1]), int(match[2] or match[1]) + 1)))
    return list(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    probes = parser.add_mutually_exclusive_group()
    probes.add_argument("--probe", action="store_true", help="用虚构资料调用一次对话模型，可能产生文本费用")
    probes.add_argument("--scenarios", action="store_true", help="用虚构对话检查三类决策，可能产生三次文本费用")
    probes.add_argument("--extended", action="store_true", help="九组虚构业务，含报价编辑校验，可能产生九次文本费用")
    probes.add_argument("--workflow", action="store_true", help="五组虚构续办和审单决策，不执行业务，可能产生五次文本费用")
    probes.add_argument("--workbench", action="store_true", help="虚构订单多轮试算与选图，最多六次文本调用，不保存、不出图")
    probes.add_argument("--evaluate", type=int, metavar="N", help="抽测 N 条虚构对话，调用已配置模型，可能产生文本费用（最多200条）")
    probes.add_argument("--cases", type=case_ids, help="只测指定编号或范围，如 2,5,11-20，可能产生文本费用")
    parser.add_argument("--repair", action="store_true", help="对结构校验失败的测评最多再调用一次模型，单独统计首答和重答")
    parser.add_argument("--offset", type=int, default=0, help="从第几条之后开始抽测，默认0")
    args = parser.parse_args()
    if args.evaluate is not None:
        if args.offset < 0 or args.evaluate < 1 or args.offset + args.evaluate > 200:
            parser.error("测试范围应在 1 到 200 之间")
    elif args.offset:
        parser.error("--offset 仅用于 --evaluate")
    if args.repair and not (args.evaluate or args.cases):
        parser.error("--repair 仅用于 --evaluate 或 --cases")
    ready = local_checks()
    if ready and args.probe:
        ready = asyncio.run(probe())
    elif ready and args.workflow:
        ready = asyncio.run(workflow_scenarios())
    elif ready and args.workbench:
        ready = asyncio.run(workbench_probe())
    elif ready and (args.scenarios or args.extended):
        ready = asyncio.run(scenarios(extended=args.extended))
    elif ready and (args.evaluate or args.cases):
        from weixin_evaluation import evaluate
        ready = asyncio.run(evaluate(simulate, args.offset, args.evaluate, selected=args.cases, repair=args.repair))
    raise SystemExit(0 if ready else 1)
