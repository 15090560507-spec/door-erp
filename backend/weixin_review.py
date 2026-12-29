"""Filter live drawings, validate each order, then prepare only the requested outputs."""
import json
import time

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

import weixin_orders as orders
import weixin_quote as pricing
import weixin_tasks as tasks
import weixin_work as work
import weixin_workspace as workspace


def verify(picks):
    catalog = tasks.catalog()
    for key, stamp in picks:
        if key not in catalog or tasks.edit_version(catalog[key]) != stamp:
            raise HTTPException(409, "审单期间绘图任务有变化，请重新核对，未创建待办。")
    return catalog


def subjects(con, binding, plan):
    generation = binding["generation"]
    selected = plan.report.picks if plan.report else []
    picks = selected
    catalog = verify(picks)
    rows = []
    if plan.row:
        rows.append(plan.row)
        key = json.loads(plan.row["content"]).get("taskId")
        if key in catalog:
            picks = [(key, tasks.edit_version(catalog[key]))]
    for key, _ in selected:
        row = con.execute("SELECT * FROM drafts WHERE uid=? AND generation=? AND json_extract(content,'$.taskId')=? "
                          "ORDER BY active DESC, updated DESC LIMIT 1", (binding["uid"], generation, key)).fetchone()
        rows.append(row or tasks.open_task(con, binding["uid"], generation, catalog[key]))
    unfinished = work.entries(con, generation)
    pending = con.execute("SELECT draft_id FROM order_revisions WHERE generation=?", (generation,)).fetchone()
    jobs = con.execute("SELECT draft_id,kind FROM agent_jobs WHERE generation=?", (generation,)).fetchall()
    items = []
    for row in rows:
        draft = json.loads(row["content"])
        task = catalog.get(draft.get("taskId")) or {}
        holds = []
        if pending and pending["draft_id"] == row["id"]:
            holds.append("有未确认的原单修改，请先核对修改稿")
        if task and not draft.get("erpVersion") and draft.get("linkedVersion") != tasks.version(task):
            holds.append("微信参数与 ERP 图纸版本不一致")
        prior = pricing.previous_for(con, row, draft)
        items.append((row, draft, task, holds, prior, unfinished.get(row["id"]),
                      {j["kind"] for j in jobs if j["draft_id"] == row["id"]}))
    return picks, items


def quote_checks(form, prior, suspended):
    if prior and (prior["quote_id"] or prior["expires"] > time.time()):
        if not prior["quote_id"] and prior["needs_edit"]:
            return ["上次报价修改尚未核对完"]
        try:
            payload = pricing.snapshot(prior)
        except pricing.NeedDetail as exc:
            return [str(exc)]
    elif suspended and suspended["payload"]:
        payload = json.loads(suspended["payload"])
    else:
        return []
    groups = payload["doorGroups"]
    if len(groups) != 1 or payload["customerName"] != form.get("dhdw"):
        return ["报价与当前客户或门组不一致"]
    return pricing.audit_items(form, groups[0])


async def run(db, binding, body, plan, app, review_order, source, check_user):
    import weixin_brain as brain

    with db() as con:
        brain.stale(con, binding)
        picks, items = subjects(con, binding, plan)
    requested = plan.review.prepare
    jobs, replies = [], []
    for pos, (row, draft, task, holds, prior, suspended, waiting) in enumerate(items, 1):
        lines = [f"{pos}. {orders.label(row)}"]
        try:
            report = await run_in_threadpool(review_order, draft)
            if report.required:
                holds.append(report.required)
            elif not holds:
                holds.extend(await run_in_threadpool(quote_checks, report.form, prior, suspended))
        except HTTPException as exc:
            if exc.status_code != 503:
                raise
            holds.append("表单规则暂时不可用，未完成检查")
        if holds:
            lines.append("需核对：" + "；".join(holds))
        else:
            lines.append("图纸参数检查通过")
            if "sheet" in requested and "线稿" not in waiting:
                lines.append(brain.propose(jobs, row, "线稿", None, "线稿可取。"))
            if "price" in requested:
                if task.get("quote_status") == "已报价" or (prior and prior["quote_id"]):
                    lines.append("已有报价，未重复试算。")
                elif (suspended and suspended["payload"]) or (prior and prior["expires"] > time.time()):
                    lines.append("有未完成试算，可单独续办，未覆盖明细。")
                elif not waiting.intersection({"报价", "单价"}):
                    if not plan.review.unitPrice:
                        lines.append(brain.propose(jobs, row, "单价", {"reviewed": True}, ""))
                    else:
                        quote = await pricing.prepare(plan.review.unitPrice, None, draft, lambda _: report,
                                                      app, source(binding["uid"], row["id"]))
                        if quote.offer:
                            quote.offer["reviewed"] = True
                            lines.append(brain.propose(jobs, row, "报价", quote.offer, quote.reply))
                        else:
                            lines.append(quote.reply)
            if waiting:
                lines.append("另有待办：" + "、".join(sorted(waiting)))
        replies.append("\n".join(lines))
    heading = plan.report.reply.splitlines()[0] if plan.report else "本单核对"
    reply = "\n\n".join([heading, *replies])
    # Never issue an approval for an amount whose detail would be truncated by the bridge.
    if len(reply.encode()) > 10500 or len(jobs) > 12:
        reply = heading + "\n本页明细过多，未创建新待办。请缩小客户或日期范围后再核对。"
        jobs = []
    check_user(binding["uid"])
    with db() as con:
        brain.stale(con, binding)
        verify(picks)
        if plan.report:
            workspace.save(con, binding["generation"], plan.report)
        return brain.save_batch(con, binding, body.mid, jobs, reply)
