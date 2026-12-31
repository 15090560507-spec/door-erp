"""Read-only projections of the shared ERP, with a short-lived private selection cursor."""
import json
import time
from collections import Counter
from datetime import date, datetime
from difflib import SequenceMatcher
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

import weixin_tasks as tasks


PAGE = 8
STATUS = ("待绘制", "待初审", "待终审", "待修改", "已通过")
LABEL = {"created": "建单", "due": "交期", "approved": "终审通过", "customer": "客户",
         "project": "项目", "door": "门型", "color": "颜色", "account": "微信接单",
         "status": "状态", "quote": "报价状态", "confirmation": "确认状态"}


class QueryError(ValueError):
    pass


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    view: Literal["overview", "count", "list", "group"] = "overview"
    groupBy: Literal["customer", "door", "status", "account", "created", "due", "approved", "color"] = "status"
    status: list[Literal["待绘制", "待初审", "待终审", "待修改", "已通过"]] = Field(default_factory=list, max_length=5)
    quote: Literal["", "已报价", "未报价"] = ""
    confirmation: Literal["", "已确认", "未确认"] = ""
    customer: str = Field(default="", max_length=120)
    door: str = Field(default="", max_length=30)
    color: str = Field(default="", max_length=40)
    project: str = Field(default="", max_length=120)
    account: str = Field(default="", max_length=60)
    dateField: Literal["created", "due", "approved"] = "created"
    start: str = Field(default="", max_length=10)
    end: str = Field(default="", max_length=10)
    page: int = Field(default=1, ge=1, le=10000)
    inherit: bool = False


class Report(NamedTuple):
    reply: str
    query: dict
    picks: list


def today():
    return datetime.now(tasks.CHINA).date()


def cleanup(con):
    con.execute("DELETE FROM agent_results WHERE expires<=? OR generation NOT IN "
                "(SELECT generation FROM bindings)", (int(time.time()),))


def save(con, generation, report, *, goal=None):
    query = dict(report.query)
    if report.picks and goal:
        # A one-turn hint only. No prior operation arguments, prices or permissions.
        revision, = con.execute("SELECT revision FROM bindings WHERE generation=?", (generation,)).fetchone()
        query["_selection"] = {"goal": goal, "revision": revision + 1}
    con.execute("INSERT OR REPLACE INTO agent_results VALUES (?,?,?,?)",
                (generation, json.dumps(query), json.dumps(report.picks), int(time.time()) + 1800))


def cursor(con, generation):
    row = con.execute("SELECT r.query,r.picks,b.revision FROM agent_results r LEFT JOIN bindings b USING(generation) "
                      "WHERE r.generation=? AND r.expires>?",
                      (generation, int(time.time()))).fetchone()
    if not row:
        return None, [], None
    query = json.loads(row[0])
    hint = query.pop("_selection", {})
    goal = hint.get("goal") if hint.get("revision") == row[2] else None
    return query, json.loads(row[1]), goal


def last(con, generation):
    return cursor(con, generation)[:2]


def context(con, generation):
    query, picks, goal = cursor(con, generation)
    # The user's filters are sufficient; don't send any rows from the result set.
    if query is None:
        return None
    return {"filters": query, "selectable": len(picks), **({"goal": goal} if goal else {})}


def selected(con, generation, index):
    _, picks = last(con, generation)
    if not 1 <= index <= len(picks):
        return None, "上次列表里没有这个序号，或列表已过期。要重新查哪些任务？"
    key, stamp = picks[index - 1]
    task = tasks.catalog().get(key)
    if not task or stamp != tasks.edit_version(task):
        return None, "列表里的这单已修改或删除，请重新查询后选择。"
    return task, ""


def conflicting_number(con, generation, text):
    token = text.strip("。！! ")
    digits = "一二三四五六七八"
    if len(token) != 1 or token not in digits + "12345678":
        return False
    index = int(token) if token.isascii() else digits.index(token) + 1
    return index <= len(last(con, generation)[1])


def project(task):
    p = task.get("params") or {}
    due = str(p.get("dhrq") or "").strip().replace(".", "-").replace("/", "-")
    try:
        delivery = datetime.strptime(due, "%Y-%m-%d").date() if due else None
    except ValueError:
        delivery = None
    return {"customer": task.get("customer") or p.get("dhdw"), "door": task.get("door_type"),
            "project": task.get("project") or p.get("gdmc"), "color": p.get("ys"),
            "account": task.get("weixin_account"), "status": task.get("status"),
            "quote": task.get("quote_status"), "confirmation": task.get("confirm_status"),
            "created": tasks.local_day(task.get("created_at")), "approved": tasks.local_day(task.get("approved_at")),
            "due": delivery}


def compact(s):
    return "".join(str(s or "").casefold().split())


def similar(name, candidates):
    """Approximation is for presenting options only, never an authorization to open an order."""
    key = compact(name)
    def score(item):
        full = compact(item[1]["customer"])
        if len(key) < 2 or not full:
            return 0
        if key in full:
            return 1
        return max(SequenceMatcher(None, key, s).ratio() for s in (full, full[-len(key):]))
    ranked = [(score(item), item) for item in candidates]
    return [item for rank, item in sorted(ranked, key=lambda x: -x[0]) if rank >= (0.5 if len(key) == 2 else 0.65)]


def listing(title, rows, query, page):
    visible = rows[(page - 1) * PAGE:page * PAGE]
    lines = [f"{title} · 共 {len(rows)} 单"]
    if visible:
        lines[0] += f" · 第 {page}/{(len(rows)+PAGE-1)//PAGE} 页"
    elif rows:
        lines.append("此页没有任务。")
    picks = []
    for number, (task, info) in enumerate(visible, 1):
        parts = [info["customer"], info["door"], task.get("size"), info["status"], info["project"],
                 info["account"], info["created"] and f"建单 {info['created']}", info["due"] and f"交期 {info['due']}"]
        lines.append(f"{number}. ERP #{task['id']} " + " · ".join(str(v)[:60] for v in parts if v))
        picks.append([task["id"], tasks.edit_version(task)])
    return Report("\n".join(lines), query, picks)


def effective_query(query, previous, text):
    """Resolve filters once for both the live query and synthetic decision checks."""
    new = query.model_dump(exclude_unset=True)
    # A page-only request needs the prior result set. Never default it to a new, unfiltered overview.
    page_only = ("page" in new and new.keys() <= {"page", "view"}
                 and ("view" not in new or (query.view in {"group", "list"} and previous
                                            and previous.get("view") == query.view)))
    inherit = query.inherit or page_only
    for key in ("customer", "project", "account", "color", "door"):
        if inherit and previous and new.get(key) == previous.get(key):
            continue
        if compact(new.get(key)) not in compact(text):
            raise QueryError(f"{LABEL[key]}条件请取自本轮原话；沿用上次条件用 inherit。")
    if inherit:
        if previous is None:
            raise QueryError("上次查询已过期，请问用户要查哪批任务。")
        previous = dict(previous)
        if "start" in new or "end" in new:
            previous.pop("start", None)
            previous.pop("end", None)
        new = {**previous, "page": 1, **new}
    new.pop("inherit", None)
    return Query.model_validate(new)


def run(con, generation, query, text, *, suggest=True):
    previous, _ = last(con, generation) if query.inherit or "page" in query.model_fields_set else (None, [])
    q = effective_query(query, previous, text)
    new = q.model_dump(exclude_unset=True)
    try:
        start = date.fromisoformat(q.start) if q.start else date.min
        end = date.fromisoformat(q.end) if q.end else date.max
        if start > end:
            raise ValueError
    except ValueError:
        raise QueryError("日期必须为有效的 YYYY-MM-DD 且开始不晚于结束。") from None
    title = ["ERP 绘图任务"]
    if q.start or q.end:
        span = q.start if start == end else f"{q.start or '不限'} 至 {q.end or '不限'}"
        title.append(f"{LABEL[q.dateField]} {span}")
    if q.status:
        title.append("/".join(q.status))
    filters = {k: getattr(q, k) for k in ("project", "account", "color", "door", "quote", "confirmation")
               if getattr(q, k)}
    title.extend(f"{LABEL[k]} {v}" for k, v in filters.items())
    rows = []
    for task in tasks.catalog().values():
        info = project(task)
        when = info[q.dateField]
        if (q.start or q.end) and (not when or not start <= when <= end):
            continue
        if q.status and info["status"] not in q.status:
            continue
        if any((compact(v) not in compact(info[k]) if k in {"project", "account"}
                else compact(v) != compact(info[k])) for k, v in filters.items()):
            continue
        rows.append((task, info))
    rows.sort(key=lambda pair: pair[1][q.dateField] or date.min, reverse=True)
    if q.customer:
        title.append(f"客户 {q.customer}")
        found = [pair for pair in rows if compact(q.customer) in compact(pair[1]["customer"])]
        if suggest and not found and (options := similar(q.customer, rows)):
            return listing(" · ".join(title) + " 未命中，以下为相近候选，请选序号（未切换）", options, new, q.page)
        rows = found
    heading = " · ".join(title)
    if q.view == "list":
        return listing(heading, rows, new, q.page)
    lines = [f"{heading} · 共 {len(rows)} 单"]
    if q.view == "overview":
        day = today()
        counts = Counter(i["status"] or "未标记" for _, i in rows)
        lines.append(f"今日新增 {sum(i['created'] == day for _, i in rows)} 单")
        lines.append(" · ".join(f"{k} {counts[k]}" for k in dict.fromkeys([*STATUS, *counts])))
    if q.view == "group":
        counts = Counter(str(i[q.groupBy] or "未标记") for _, i in rows)
        groups = sorted(counts.items(), reverse=True) if q.groupBy in {"created", "due", "approved"} else counts.most_common()
        pages = max(1, (len(groups) + PAGE - 1) // PAGE)
        lines.append(f"按{LABEL[q.groupBy]}统计，共 {len(groups)} 组 · 第 {q.page}/{pages} 页"
                     if q.page <= pages else "此页没有分组。")
        lines.extend(f"{name}：{n} 单" for name, n in groups[(q.page-1)*PAGE:q.page*PAGE])
    return Report("\n".join(lines), new, [])
