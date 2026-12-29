"""Synthetic decision benchmark. Never imported by the production message handler."""
from collections import Counter
from datetime import timedelta
from typing import NamedTuple

from fastapi import HTTPException

import weixin_agent as agent
import weixin_quote as pricing
import weixin_workspace as workspace


class Case(NamedTuple):
    category: str
    text: str
    expected: list
    context: dict


def cases():
    # Interleave categories so a small sample exercises more than one capability.
    today = workspace.today()
    for i in range(10):
        def phrase(variants):
            return variants.split("|")[i]

        def single(category, variants, expected, **kwargs):
            return Case(category, phrase(variants), [expected], kwargs)

        yield single("总览", "看看厂里的任务情况|任务总览发下|现在活儿都到哪一步了，分状态说|绘图任务整体什么进度|"
                     "任务看板给我个概况|图纸这块现在总共几单各阶段多少|全厂图纸状态汇总|系统里图纸流转概况|"
                     "帮我看ERP任务总览|简单汇报下所有制图任务", {"name":"tasks", "query":{"view":"overview"}})
        yield single("接续改图", "颜色深一点|右边太亮压一下|上面的纹路再轻些|别的保持，拉手稍微短一点|"
                     "反光太重了收一收|金属感能不能再强点，做一版|这版线太粗，细些|把圆盘缩小些，原位|"
                     "再给它加一点层次|就沿用刚才那版，铜色暖点", {"name":"edit"},
                     turns=[{"question":"出张效果图","answer":"已发正面效果图。"}],
                     render={"previousMode":"front","followingImage":True})
        rate = (1480, 1600, 1750, 1520, 980, 1100, 1900, 1350, 2100, 1680)[i]
        yield single("单价接续", "1480|一千六一平|1750每平方|算1520|每平九百八|1100/平|一千九百元一平|"
                     "门体就1350吧|两千一每平米|还是按1680来", {"name":"price","unitPrice":rate},
                     turns=[{"question":"这单报个价","answer":"门体每平方米报多少钱？"}], awaiting="unitPrice")
        yield single("同事任务", "查下测试乙的单|测试乙那张打开|对一下测试乙的资料|麻烦调出测试乙订单|"
                     "切过去看下测试乙|测试乙那单给我看看|看下同事录的测试乙|帮我把测试乙那张找出来|"
                     "现在先看测试乙的|把测试乙的单给我核对", {"name":"open","target":{"customer":"测试乙"}})
        yield single("只讨论", "别生成，先聊配色|只讨论下换成窄框好不好|不改图，解释下这两种材质|"
                     "假设做成磨砂有什么优点，先不操作|只想知道怎么选锁|先别报价，讲讲计价思路|"
                     "不用做图，说说哪种纹理显高级|不录单，聊一下气窗|问个常识，对开门有什么特点|"
                     "不操作，介绍一下边框工艺", {"name":"chat"},
                     turns=[{"question":"门板有哪两种材料可以选？","answer":"可以选不锈钢镀铜和纯铜。"}] if i == 2 else [])
        yield single("按状态计数", "等着画的有几单|待绘制总数|还有多少张没开画|几单处于待绘制|"
                     "全厂还没画的一共多少|待绘制数量说下|没开始绘制的图纸数量|还有几张待绘制|"
                     "排队等制图的几单|算算还没画的总数", {"name":"tasks","query":{"view":"count","status":["待绘制"]}})
        yield single("选单", "第二个打开|看一下第2个|第二份给我对一下|先核第二单|我说的是第二个|"
                     "第二张详细信息|第2单打开看|第二条调出来|第二份订单呢|看列表第二个",
                     {"name":"open","target":{"pick":2}}, last_tasks={"filters":{"view":"list"},"selectable":4})
        yield single("线稿", "给个这单的线稿|订货单线图来一张|这份出张线稿|画个黑白线稿|先给我看线稿图|"
                     "帮忙出线稿|线稿先看下|这门的线稿发来|来张这单线稿|要一张当前订单的线稿", {"name":"sheet"})
        yesterday = (today - timedelta(days=1)).isoformat()
        yield single("跨日", "昨天建了几单|昨天新增图纸共几张|昨天ERP进了几单|昨天录的图纸多少单|"
                     "查昨日建单数量|昨天新加的任务总数|昨天建单数报一下|昨日新增任务有多少|"
                     "统计昨天新增绘图任务的数量|昨天新建几份订单",
                     {"name":"tasks","query":{"view":"count","dateField":"created","start":yesterday,"end":yesterday}})
        yield single("原单变更提议", "原单批注写上包装加固|车间批注再补个防刮|原单上墙厚改到260|"
                     "原单开向换成右外|这单在ERP里颜色改3号色|原单交期改下月一号|生产单备注加装护角|"
                     "把车间批注清掉，修改原单|把原单锁体换成标准锁体|订单里生产批注改成分箱运输",
                     {"name":"revise"})
        quote = {"doors":1,"mode":"outerArea","rows":[[1,"门体","m2",None,1500],[2,"隔音条","套",1,180],
                                                         [3,"上楼","趟",1,90]]}
        yield single("追加项目", "补个运费300|别漏掉运费，300元|再列运费三百|加一项运费300元|"
                     "运费300也算进去|另计运费300|还缺一行运费300|运费收300加上去|单子里再放个运费三百块|"
                     "单独列一笔运费300", {"name":"quote_edit","edits":[{"op":"add","label":"运费","price":300}]},
                     quote=quote)
        yield single("合并明细", "二三两项打包一套250|把02和03并成一项250元一套|隔音条跟上楼合起来算一套250|"
                     "上楼和隔音条并成一条一套250|第2第3条合报250一套|后两项改一项套餐250元一套|"
                     "隔音条+上楼合项250/套|把隔音条上楼放一起一套收250|2、3做成组合一套250|"
                     "隔音条和上楼不分开列，一套250元", {"name":"quote_edit","edits":[{"op":"regroup","items":[{"price":250,"unit":"套"}]}]},
                     quote=quote)
        yield single("报价追问", "增加安装费|还有运费没加|再列一个吊装费|再收一笔搬运费|另算护角费|"
                     "再加个木箱费|多一笔包装费|把送货费也加进去|缺个夜间施工费加一下|补一条打孔费",
                     {"name":"clarify","about":"quote_edit"},quote=quote)
        yield single("分组", "按客户排下图纸量|各家分别有几单|哪个客户下单最多|客户图纸量排行|"
                     "订单量按客户汇总|按客户统计任务|查客户图纸数量排名|各客户各自多少单|"
                     "客户维度汇总下绘图任务|看下客户单量分布", {"name":"tasks","query":{"view":"group","groupBy":"customer"}})
        yield single("按交期", "今天到交期的列下|把今天交付的单找出来|今天该交货的都有谁|"
                     "今天要交货的单子列一下|今天交期的任务明细|今天交货的有哪些|交期是今天的列给我|"
                     "给我今天要交的订单列表|今天交付任务清单|交货日期在今天的哪些单",
                     {"name":"tasks","query":{"view":"list","dateField":"due","start":today.isoformat(),"end":today.isoformat()}})
        yield single("翻页", "下一页|往后翻一页|再给我看后面一页|第2页看看|继续下一页|第二页|"
                     "后面一页也列一下|切到第二页|再往后看一页|同一批下一页", {"name":"tasks","query":{"inherit":True,"page":2}},
                     last_tasks={"filters":{"view":"list","page":1,"status":["待初审"]},"selectable":8})
        yield single("换人报价", "测试丙报价每平1650|先给测试丙算一下，1650一平|测试丙每平方1650报一下|"
                     "给测试丙门体单价1650试算|测试丙按1650/平出报价|按1650元每平给测试丙算|"
                     "测试丙的门按每平1650算一下|报测试丙1650元/平|单价1650元一平，测试丙报价|"
                     "测试丙按每平方米1650元给价", {"name":"price","target":{"customer":"测试丙"},"unitPrice":1650})
        yield single("临时外观", "用3号色做正面效果图订单|正面效果图订单改用3号色试一版|"
                     "3号色生成一份正面效果图订单|来一张正面效果图订货单，用3号色|重出正面效果图订单颜色3号色|"
                     "正面效果图订单就用3号色出|正面订单渲染试3号色|这份出正面效果图订单，颜色换3号色|"
                     "3号色出正面渲染订单|正面效果图订单按3号色重来", {"name":"render","layout":"front","appearance":{"ys":"3号色"}})
        yield single("上一单", "回到上一单|看刚才那份|切回刚刚那张|上一个客户的单调出来|回到之前那笔|"
                     "打开上一份订单|切回刚才那个客户|看前面那份订单|上一个客户那张看看|上单再看一下",
                     {"name":"open","target":{"previous":True}},
                     turns=[{"question":"从测试甲切到测试乙","answer":"现在是测试乙。"}])
        yield Case("多客户", phrase("测试甲每平1650报价，测试乙线稿|给测试甲按每平1650算，给测试乙出线稿|"
                   "测试甲报1650/平，测试乙画线稿|测试甲按单价1650报价，测试乙线稿发我|测试甲一平1650算价，测试乙先出线稿|"
                   "测试甲每平1650试算，测试乙出张线稿|测试甲报每平1650，测试乙要线稿|测试甲给价1650元一平，测试乙来张线稿|"
                   "测试甲单价1650算一下，测试乙画线稿|测试甲门体1650/平报价，测试乙线稿图"),
                   [{"name":"price","unitPrice":1650,"target":{"customer":"测试甲"}},
                    {"name":"sheet","target":{"customer":"测试乙"}}], {})


def matches(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(matches(actual.get(k), v) for k, v in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            matches(a, b) for a, b in zip(actual, expected))
    return actual == expected


def verify(case, tools, report=None):
    def reject(reason):
        if report:
            report("决策差异：" + reason)
        return False

    if len(tools) != len(case.expected):
        return reject(f"需要 {len(case.expected)} 项，实际 {len(tools)} 项。")
    for tool, expected in zip(tools, case.expected):
        if tool.name != expected["name"]:
            return reject(f"预期 {expected['name']}，实际 {tool.name}。")
        if tool.target != agent.Reference(**expected.get("target", {})) or tool.other:
            return reject("订单对象不一致，请核对客户、当前单、上一单或列表序号。")
        if tool.unitPrice != expected.get("unitPrice"):
            return reject(f"门体单价预期 {expected.get('unitPrice', '不指定')}，实际 "
                          f"{tool.unitPrice if tool.unitPrice is not None else '未提供'}。")
        if tool.name in {"chat", "clarify"} and not tool.answer.strip():
            return reject("没有回复正文。")
        if tool.name == "quote_edit":
            for edit in tool.edits:
                if edit.op == "add" and edit.quantity not in (None, 1):
                    return False
                if edit.op == "regroup":
                    rows = {"2":2, "02":2, "隔音条":2, "3":3, "03":3, "上楼":3}
                    if (len(edit.sources or []) != 2 or {rows.get(str(s)) for s in edit.sources} != {2, 3}
                            or not edit.items or edit.items[0].quantity not in (None, 1)):
                        return False
        if tool.name == "tasks":
            previous = case.context.get("last_tasks", {}).get("filters")
            wanted = workspace.effective_query(workspace.Query(**expected["query"]), previous, case.text)
            try:
                actual = workspace.effective_query(tool.query or workspace.Query(), previous, case.text)
            except workspace.QueryError as exc:
                return reject(str(exc))
            if actual != wanted:
                differences = []
                for key in workspace.Query.model_fields:
                    a, b = getattr(actual, key), getattr(wanted, key)
                    if a != b:
                        # No free-form model content or customer names in diagnostics.
                        details = f" 预期 {b}，实际 {a}" if key in {
                            "view", "page", "groupBy", "status", "dateField", "quote", "confirmation"} else ""
                        differences.append(key + details)
                return reject("；".join(differences))
        elif not matches(tool.model_dump(), expected):
            return reject("工具已选对，但明细或参数未匹配。")
    return True


def ranges(ids):
    groups = []
    for n in sorted(set(ids)):
        if groups and n == groups[-1][1]+1:
            groups[-1][1] = n
        else:
            groups.append([n, n])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in groups)


async def evaluate(simulate, offset, count, *, selected=None, repair=False):
    bank = list(cases())
    indices = selected or list(range(offset+1, offset+count+1))
    failures = Counter()
    incomplete, failed = [], []
    recovered = retried = consecutive = 0
    print(f"虚构对话决策测评：{len(indices)} 条，不执行 ERP 操作。需额外查询的回答不计通过。", flush=True)
    for pos, index in enumerate(indices):
        case = bank[index-1]
        repairs = [] if repair else None
        messages = []
        try:
            ok = await simulate(case.text, lambda tools: verify(case, tools, messages.append), **case.context,
                                repairs=repairs, report=messages.append, fail_fast=True)
        except HTTPException as exc:
            incomplete.append(index)
            consecutive += 1
            print(f"{index:03} {case.category} 未完成：{exc.detail}", flush=True)
            # Do not repeat billable requests or continue through a persistent outage or quota error.
            if not getattr(exc, "transient", False) or consecutive >= 3:
                incomplete.extend(indices[pos+1:])
                break
            continue
        consecutive = 0
        if not ok:
            failures[case.category] += 1
            failed.append(index)
            if case.context.get("awaiting") == "unitPrice":
                rate = pricing.rate_answer(case.text)
                if rate is not None:
                    messages.append(f"微信待单价状态可在本地解析为 {rate:g} 元/平，未计入模型通过数。")
        if repairs:
            retried += 1
            recovered += int(ok)
        status = "重答通过" if ok and repairs else "通过" if ok else "未通过"
        print(f"{index:03} {case.category} {status}", flush=True)
        for message in messages:
            print("    " + message, flush=True)
    completed = len(indices) - len(incomplete)
    passed = completed - len(failed)
    print(f"已完成 {completed}/{len(indices)}，未完成 {len(incomplete)} 条。")
    if repair and completed:
        print(f"首答通过 {passed-recovered}/{completed}；重答 {retried} 条，其中纠正 {recovered} 条。")
    if completed:
        print(f"决策通过 {passed}/{completed}；未通过分布：{dict(failures)}")
    if failed:
        print("未通过编号：" + ranges(failed))
    if incomplete:
        args = "--cases " + ranges(incomplete) + (" --repair" if repair else "")
        print("仅续测未完成项：sudo docker exec door-backend python -m weixin_doctor " + args)
    return bool(completed) and not failures and not incomplete
