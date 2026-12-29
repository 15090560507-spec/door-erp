"""Resolve Weixin commands against this binding's drafts and shared ERP drawings."""
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

import weixin_tasks


class Selection(NamedTuple):
    row: sqlite3.Row | None = None
    command: str = ""
    reply: str = ""
    unresolved: bool = False


PAGE_SIZE = 8
ACTION = re.compile(r"报价|报个价|单价|线稿|订单图|订货单|效果图|渲染图|草稿")
VERB = r"(?:直接|重新|再)?(?:生成|出|打印|查看|重发|发我|发|做|来|改|该|看)(?:一?[个张份])?"
LOOKUP = r"(?:请|麻烦)?(?:帮我)?(?:查一下|查询|查看|看看|看一下|查|打开|调出)"
DETAIL = r"(?:订单|单子|参数|任务|图纸|信息|资料|订单信息|订单详情|订单资料)"


def color_request(con, uid, generation, text, with_image, pending):
    """Keep an explicit reference image out of OCR and the order's production fields."""
    value = re.sub(r"[\s，,。.!！?？、~～：:]+", "", text)
    short = re.fullmatch(r"如图颜色|颜色如图|按这个颜色|就这个颜色|这张|参考这个|色板|色卡|色样|按图颜色|颜色参考这张|(?:只)?参考(?:这张图的?)?颜色|配色|只用颜色", value)
    if pending and ((not value and with_image) or short):
        return pending["mode"], None
    if not with_image and value in {"如图颜色", "颜色如图", "按图颜色"}:
        return "", Selection(reply="还没有收到这单的有效色板。请先发“客户名 按色板生成订单效果图”，再发一张图片。")
    if re.search(r"不要|别|取消|不用|不需要|修改订单|改色号|报价|单价|新单", value):
        return "", None
    cue = re.search(r"色板|色卡|色样|颜色(?:参考|参照|按|照|如|用|跟)|(?:如图|参考|参照|按|照|用|跟).{0,10}(?:颜色|配色)|"
                    r"参考(?:这个|这张图|图片)(?:生成|渲染)|按图配色", value)
    if not cue or not ((with_image and short) or re.search("效果图|渲染|订单图|线稿|订货单|出图", value)):
        return "", None
    # Customer references come before the color/drawing instruction. Never guess an unknown customer.
    prefix = re.split(r"效果图|渲染|正面|反面|背面|双面|正反面|订单|订货单|线稿", value[:cue.start()], 1)[0]
    prefix = re.sub(r"^(?:麻烦|请)?(?:帮我|给我|给|把|为)?(?:" + VERB + r")?", "", prefix)
    prefix = re.sub(r"(?:" + VERB + r")?(?:按|用|照|参考)?(?:这张|这个|下面)?的?$", "", prefix)
    selection = None
    if prefix and prefix not in {"这单", "当前", "本单", "这张图", "图中", "如图"}:
        selection = select(con, uid, generation, "切换到" + prefix)
    else:
        # The customer can follow the sample instruction: “按这个颜色给张三生成订单效果图”.
        tail = re.search(r"(?:给|为|帮)(.+?)的?(?:生成|出一张|做一张|做个|订单效果图)", value[cue.start():])
        if tail and tail[1] not in {"我", "这单", "本单"}:
            selection = select(con, uid, generation, "切换到" + tail[1])
        elif re.search("老板|先生|女士|师傅", value):
            selection = Selection(reply="请先发“切换到客户名”选定订单，再发送色板要求。")
    mode = "front" if re.search(r"订单|线稿|订货单|单子", value) else "effect"
    if re.search(r"正反面|双面|正面和?(?:背|反)面", value):
        mode = "both"
    elif re.search(r"反面|背面", value):
        mode = "back"
    return mode, selection


def label(row):
    data = json.loads(row["content"])
    fields = {f["key"]: f["value"] for f in data["fields"]}
    date = datetime.fromtimestamp(row["updated"], timezone(timedelta(hours=8))).strftime("%m-%d")
    size = "×".join(str(fields[k]) for k in ("dw", "dh") if fields.get(k))
    details = [fields.get("dhdw") or "未填客户", fields.get("door_type"), size,
               fields.get("gdmc"), fields.get("ddh"), data.get("taskId"), date]
    if data.get("erpVersion"):
        task = weixin_tasks.catalog().get(data["taskId"])
        if task:
            return weixin_tasks.label(task) + ("（当前）" if row["active"] else "")
    return f"#{row['id'][:8]} " + " · ".join(str(s) for s in details if s) + ("（当前）" if row["active"] else "")


def drawing_choices(target, matches, *, explicit=False, partial=False, door="", day=None):
    tasks = (list(weixin_tasks.catalog().values()) if not target and day else
             weixin_tasks.find(target, partial=partial and (explicit or not matches)))
    if not tasks and not matches and target.startswith("客户"):
        tasks = weixin_tasks.find(target[2:].lstrip("：:"), partial=partial)
    if door:
        tasks = [t for t in tasks if t["door_type"] == door]
    if day:
        tasks = [t for t in tasks if weixin_tasks.local_day(t.get("created_at")) == day]
    return tasks


def match_drawings(con, uid, generation, target, matches, *, explicit=False, partial=False, choices=None):
    """Combine only this binding's matches with ERP forms, never another user's drafts."""
    if not explicit and matches and target.startswith("#"):
        return matches, ""
    tasks = choices if choices is not None else drawing_choices(target, matches, explicit=explicit, partial=partial)
    if not tasks:
        return ([] if explicit else matches), ""
    if len(tasks) > 1:
        if not explicit and {json.loads(r["content"]).get("taskId") for r in matches} == {t["id"] for t in tasks}:
            return matches, ""
        return [], weixin_tasks.listing(tasks, heading="找到多份 ERP 绘图任务，请选编号")

    task = tasks[0]
    if not explicit:
        linked, others = [], []
        for row in matches:
            data = json.loads(row["content"])
            if data.get("taskId") == task["id"]:
                linked.append(row)
            elif data.get("taskId") or not data.get("question") or any(f["key"] != "dhdw" for f in data["fields"]):
                others.append(row)
        # A name-only draft should not block the finished order. A different identifiable
        # order must be disambiguated before pricing, rendering or changing focus.
        if others:
            lines = ["找到多份订单，请按编号选择：", weixin_tasks.label(task)]
            lines.extend(label(row) for row in others[:PAGE_SIZE])
            lines.append(f"例如“ERP #{task['id']}”或“切换到 #{others[0]['id'][:8]}”。")
            return [], "\n".join(lines)
        if linked:
            return linked, ""
    return [weixin_tasks.open_task(con, uid, generation, task)], ""


def recent_orders(rows, page, *, private=False):
    # Keep only one entry per drawing. Do not create a private cursor for every ERP task.
    entries, linked = [], set()
    for row in rows:
        data = json.loads(row["content"])
        if private and data.get("erpVersion") and not data.get("linkedVersion"):
            continue
        linked.add(data.get("taskId"))
        entries.append((row["updated"], row, None))
    if not private:
        for task in weixin_tasks.catalog().values():
            if task["id"] in linked:
                continue
            try:
                stamp = datetime.fromisoformat(task.get("created_at") or "").timestamp()
            except (ValueError, TypeError, OSError, OverflowError):
                stamp = 0
            entries.append((stamp, None, task))
    entries.sort(key=lambda item: item[0], reverse=True)
    start = (page - 1) * PAGE_SIZE
    items = entries[start:start + PAGE_SIZE]
    if not items:
        return Selection(reply="本页暂无订单。" if entries else "暂无微信草稿。" if private else "暂无微信订单或 ERP 绘图任务。")
    lines = ["我的微信草稿" if private else "最近订单 · 微信及 ERP 绘图任务"]
    lines.extend(label(row) if row else weixin_tasks.label(task) for _, row, task in items)
    lines.append("可直接发客户名和要求，或发“#编号 生成线稿”。")
    if len(entries) > start + PAGE_SIZE:
        lines.append(f"下一页：{'最近草稿' if private else '最近订单'}{page + 1}")
    return Selection(reply="\n".join(lines))


def select(con, uid, generation, text, *, specified=False):
    # Keep prices intact: never turn separate numbers or a comma into a new unit price.
    compact = re.sub(r"\s+", "", text).strip("。！!？?.")
    page = re.fullmatch(r"(?:请|帮我)?(?:查看|查一下|查|列出|看看)?(?:最近)?(?:ERP(?:系统)?(?:里面?的?|中的?|的)?"
                        r"(?:最近)?(?:绘图任务|图纸任务|任务|订单|单子)|绘图任务|图纸任务)(?:列表)?(?:第?(\d{1,5})页?)?", compact, re.I)
    if page:
        return Selection(reply=weixin_tasks.listing(list(weixin_tasks.catalog().values()), max(1, int(page[1] or 1))))
    recent = re.fullmatch(r"(?:请|麻烦)?(?:帮我)?(?:查看|查一下|看看|看下|列出|显示|发我)?"
                          r"(最近的?订单|历史订单|订单列表|草稿列表|最近草稿)(?:第?(\d{1,4})页?)?", compact)
    explicit = bool(re.search("ERP|绘图任务|图纸任务", compact, re.I))
    lookup = re.fullmatch(LOOKUP + r"(.+?)的?" + DETAIL, compact)
    if not recent and (explicit or lookup):
        if compact.startswith(("新单", "另开一单", "新订单", "开新单")):
            return None
        compact = re.sub(r"(?:在|从)?ERP(?:系统)?(?:里面?的?|中的?|的)?(?:绘图任务|图纸任务|任务|订单)?|绘图任务|图纸任务",
                         "", compact, count=1, flags=re.I).strip("，,:：")
        compact = re.sub("^" + LOOKUP, "", compact)
        if not ACTION.search(compact):
            compact = re.sub(r"的?" + DETAIL + "$", "", compact)
        if not compact:
            return Selection(reply=weixin_tasks.listing(list(weixin_tasks.catalog().values())))
        if not specified and not ACTION.search(compact) and not compact.startswith(("#", "切换", "切到", "选单", "选择")):
            compact = "切换到" + compact
    switch = re.fullmatch(r"(?:切换到|切换至|切换|切到|选单|选择)(.+)", compact)
    code = re.fullmatch(r"#([0-9a-fA-F]{8})(.*)", compact)
    action = (re.search(r"报价|单价|报个价|(?:只|仅)(?:需要)?[报算计]|门体|整门|主门|每平|\d+(?:\.\d+)?元?(?:每|/|一)?(?:平|㎡)", compact)
              if specified else ACTION.search(compact))
    if not (recent or switch or code or action) or compact.startswith(("新单", "另开一单", "新订单", "开新单")):
        return None

    command = "查看草稿"
    if code:
        target = "#" + code[1].lower()
        command = code[2].lstrip("，,:：") or command
        if command.startswith(("确认", "新单", "另开一单", "开新单", "新订单")):
            return Selection(reply="请先切换到目标订单，核对后再单独确认。")
    elif switch:
        target = switch[1]
    elif not recent:
        # “生成张三的报价单” and “张三的单门生成订单线稿图” have the same reference.
        prefix = re.sub(r"[，,。！!？?：:]+", "", compact[:action.start()])
        if re.search(r"这张|这幅|上张|上一张|刚才|做成|放在|换成|修改|改成|调整|取消|先别|不要", prefix):
            return None
        target = re.sub(r"^(?:麻烦|请)?(?:帮我|给我)?(?:给|把|为)?(?:" + VERB + r")?(?:之前输入的|之前的)?", "", prefix)
        if action[0] in {"报价", "报个价"}:
            target = target.removeprefix("报")
        target = re.sub(r"(?:订货单|订单)$", "", target)
        target = re.sub(VERB + r"$", "", target)
        target = re.sub(r"(?<=.)(?:这|那)?(?:订货单|订单|单子)的?$", "", target)
        if specified:
            target = re.sub(r"^(?:给|为)", "", target)
            target = re.sub(r"(?<=.)(?:这|那)(?:一)?(?:张单子?|份订单|个订单|单)的?$", "", target)
            target = target.removesuffix("的")
        command = compact[action.start():]
        if action[0] in ("效果图", "渲染图"):
            side = re.search(r"(?:带上?|附带|带有)?(?:正反面|正面|反面|背面|双面)?$", target)[0]
            if side:
                target = target[:-len(side)]
                command = side + command
        if not target or target in {"这单", "该单", "本单", "这个", "这", "当前", "当前单", "这个单子",
                                    "这条单子", "当前订单", "给这单", "直接", "一下", "个", "一张", "一份"}:
            return None
        if re.search(r"不|别|确认|每平|平方|/|[宽高]\d", target):
            return None

    rows = con.execute("SELECT * FROM drafts WHERE uid=? AND generation=? ORDER BY updated DESC, rowid DESC",
                       (uid, generation)).fetchall()
    if not code and not (switch and target.startswith("#")):
        rows = weixin_tasks.unique(rows)
    if recent:
        return recent_orders(rows, max(1, int(recent[2] or 1)), private="草稿" in recent[1])

    matches = []
    for row in rows:
        data = json.loads(row["content"])
        fields = {f["key"]: f["value"] for f in data["fields"]}
        name = re.sub(r"\s+", "", fields.get("dhdw") or "")
        kind = fields.get("door_type") or ""
        keys = {"#" + row["id"][:8], data.get("taskId"), fields.get("ddh")}
        if name:
            keys.update({name, name + "的"})
            if kind:
                keys.update({name + kind, name + "的" + kind})
        if target in keys:
            matches.append(row)
    if specified and not matches and not code and len(target) >= 2:
        matches = [row for row in rows if any(f["key"] == "dhdw" and str(f["value"]).endswith(target)
                                              for f in json.loads(row["content"])["fields"])]
    if explicit or not matches or command != "草稿":
        matches, error = match_drawings(con, uid, generation, target, matches, explicit=explicit,
                                       partial=(explicit or bool(lookup)) and command == "查看草稿")
        if error:
            return Selection(command=command, reply=error)
        if not matches and (explicit or lookup):
            return Selection(command=command, reply=f"ERP 未找到“{target}”的绘图任务。请核对客户、订单号或任务编号。")
    if not matches:
        if specified:
            current = next((row for row in rows if row["active"]), None)
            hint = "\n当前是 " + label(current) if current else ""
            relative = re.search("上一|刚才|之前|前面|昨天|今天|前天|那个|那单|这份|这个|上一?单", target)
            return Selection(command=command, reply=f"未找到“{target}”对应的订单，尚未报价。{hint}",
                             unresolved=not code and bool(relative))
        # Leave ordinary requests such as “重新生成线稿图” and field edits to intake.
        if not (switch or code or "的" in target or re.search(VERB, prefix)
                or action[0] in {"报价", "单价", "报个价", "订单图"}):
            return None
        return Selection(reply="在你的微信订单和 ERP 绘图任务中未找到匹配的单子。请核对客户名或发送 ERP 任务编号。"
                         "同事的微信订单需填齐必填项，旧草稿可由本人发“同步到ERP”。",
                         unresolved=not (switch or code))
    if len(matches) > 1:
        lines = ["找到多份订单，请核对客户和门型，未切换："] + [label(row) for row in matches[:PAGE_SIZE]]
        if specified:
            return Selection(command=command, reply="\n".join(lines))
        lines.append(f"请指定编号，例如：#{matches[0]['id'][:8]} {command}")
        return Selection(reply="\n".join(lines))
    if re.fullmatch(r"报价单?(?:的?图(?:片)?)?", command):
        generate = (command in {"报价", "报价单"} and re.search(r"生成|出一份|做一份", compact)
                    and json.loads(matches[0]["content"]).get("erpVersion"))
        command = "报价" if generate else "查看报价单"
    elif re.fullmatch(r"(?:订单|订货单)图?", command):
        command = "生成线稿"
    elif command == "草稿":
        command = "查看草稿"
    return Selection(matches[0], command)
