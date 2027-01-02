"""Wire ERP tools to a single authenticated Weixin conversation."""
import json
from dataclasses import replace
import subprocess

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from door_intake import FIELDS
from erp_agent import Session, ToolError
import weixin_agent as agent
import weixin_cad as cad
import weixin_effect
import weixin_quote as pricing
import weixin_review as audit
import weixin_work as work


class Subject(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    target: agent.Reference = Field(default_factory=agent.Reference)


class Order(Subject):
    keys: list[str] = Field(default_factory=list, max_length=8)


class RecentPlans(Subject):
    group: int = Field(default=1, ge=1, le=3)


class Assets(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    q: str = Field(min_length=1, max_length=40)


class Draft(Subject):
    ref: str = Field(default="", max_length=12)
    changes: dict[str, int | str | dict[str, int]] = Field(default_factory=dict, max_length=12)


class Estimate(Draft):
    unitPrice: float = Field(gt=0, le=9999999.99, allow_inf_nan=False)
    evidence: str = Field(default="", max_length=120)


class SelectionNeeded(Exception):
    def __init__(self, plan):
        self.plan = plan


class DesignSession(Session):
    """Trial calculations and version selection are independent of storage and delivery."""

    rechecking = False
    resuming_plan = False

    def enable_design(self, text, base_version, review, calculate):
        self.text, self.base_version, self.review, self.calculate = text, base_version, review, calculate
        self.register("draft", Draft, "检查图纸，按 target 或 ref 试改 changes，返回新 ref，不改原单", self.draft)
        self.register("estimate", Estimate, "按 target 或 ref 试算，必填 unitPrice；可附原话 evidence、changes", self.estimate)

    def version(self, call):
        if call.ref:
            if call.target != agent.Reference():
                raise ToolError("ref 已锁定对应客户，不可同时指定 target。")
            base = self.get(call.ref)
        else:
            base = self.base_version(call.target)
        return cad.revise(base, call.changes, self.text, self.review)

    def draft(self, call):
        version = self.version(call)
        return {"ref": self.store(version), **version.details()}

    def estimate(self, call):
        evidence = call.evidence or self.text
        if not pricing.trial_rate(self.text, evidence, call.unitPrice):
            raise ToolError("单价需有本轮原话依据，evidence 保留价格及每平单位，不能拿尺寸、旧价去试算。")
        version = self.version(call)
        try:
            quote = self.calculate(version.form, call.unitPrice)
        except (ValueError, OSError, KeyError, RuntimeError, subprocess.SubprocessError):
            raise ToolError("试算没有完成，请核对尺寸、门套和配件。") from None
        version = replace(version, summary=quote.reply, total=quote.total, trial=quote.trial)
        result = {**version.details(), "total": quote.total, "unitPrice": call.unitPrice}
        # Differences are ERP calculations, never compared across unrelated orders.
        for key, earlier in self._versions.items():
            if earlier.row_id == version.row_id and earlier.total is not None:
                result["difference"] = {"base": key, "yuan": round(quote.total - earlier.total, 2)}
                break
        return {"ref": self.store(version), **result}

    def describe_tools(self, context):
        context["tools"] = self.catalog()
        context["readsRemaining"] = min(context["readsRemaining"], self.remaining)
        if self._versions:
            context["availableOutputs"] = {
                key: ["summary", "dxf", "sheet"] + (["estimate"] if v.summary else [])
                for key, v in self._versions.items()
            }

    def delivery(self, result):
        """Use the same delivery validation in live dialogue and the isolated probe."""
        if "inspect" in result:
            return None
        raw = result.get("tool")
        name = raw.get("name") if isinstance(raw, dict) else None
        if name == "clarify":
            return None
        versions = None
        included = set()
        if name == "deliver":
            if any(result.get(k) for k in ("fields", "questions", "drawing", "lookup", "orderIntent")):
                raise ToolError("交付版本不能同时操作订单。")
            try:
                tool = agent.Tool.model_validate(raw)
            except ValidationError:
                raise ToolError("每个 outputs 项只能有一个 ref 和一个 format，格式必须在 availableOutputs 中。") from None
            versions = self.outputs(tool)
            included = {item.ref for item in tool.outputs if item.format == "estimate"}
        if self.resuming_plan and name != "chat" and not any(v.restored for v, _ in versions or ()):
            raise ToolError("要继续方案请用找回的副本 ref 和 deliver；无匹配方案时请追问，不能直接换成原单。")
        trials = [key for key, version in self._versions.items() if version.summary]
        omitted = [key for key in trials if key not in included]
        if not self.rechecking and len(trials) > 1 and omitted:
            self.rechecking = True
            raise ToolError("交付复核：尚未列入交付的试算为 " + "、".join(omitted) +
                            "。请按用户原话分别核对需要展示的金额、需要给的文件和选择条件。"
                            "只交付用户所需结果；若有意省略中间试算，可保持选择。用 deliver 返回完整清单。")
        if self.rechecking and name not in {"deliver", "chat"}:
            raise ToolError("复核时不能切换到其他业务操作，请明确需要的版本。")
        return versions

    def outputs(self, tool):
        if not tool.outputs or tool.model_dump(exclude_defaults=True).keys() - {"name", "outputs"}:
            raise ToolError("deliver 只接收 outputs，每项含 ref 和 format。")
        versions = []
        for output in tool.outputs:
            version = self.get(output.ref)
            if output.format == "estimate" and not version.summary:
                raise ToolError("此版尚未试算；先对本版调用 estimate，再使用新 ref。")
            if (version, output.format) in versions:
                raise ToolError("重复交付同一结果。每种格式每个版本只交付一次。")
            versions.append((version, output.format))
        return versions


class Workbench(DesignSession):
    def __init__(self, deadline, db, binding, text, require_target, stale, snippet, services):
        super().__init__(deadline)
        self.db, self.binding, self.text = db, binding, text
        self._reviewed = {}
        self.require_target, self.stale, self.snippet = require_target, stale, snippet
        self.register("order", Order, "按 target 读订单，keys 为必需的字段键数组", self.order)
        self.register("progress", Subject, "按 target 查本微信该单的接单、报价、线稿和出图进度，不切换订单", self.progress)
        self.register("quote", Subject, "按 target 读本微信可见报价行", self.quote)
        self.register("render", Subject, "按 target 读出图状态", self.render)
        self.register("assets", Assets, "q 是当前消息里的素材检索词", self.assets)
        if services:
            self.review_order, review, app = services
            self.register("audit", Subject, "按 target 核对图纸、配件、报价风险和待办，返回问题和状态", self.audit)
            self.register("recent_cad", Subject, "按 target 取本微信该单近期交付过的 CAD 副本，最新在前", self.recent_cad)
            self.register("recent_plans", RecentPlans, "按 target 取已展示的临时方案，group=1最近一组，2上一组，3再前一组", self.recent_plans)
            self.enable_design(text, self.load_order, review,
                               lambda form, rate: pricing.preview(app, form, "", rate, simulation=True))

    def execute(self, calls):
        try:
            return super().execute(calls)
        finally:
            self._reviewed.clear()

    def reviewed_order(self, row):
        # Share only the unmodified base within this group. Check the live ERP version
        # on every reuse; changed variants still go through cad.revise independently.
        key = (row["id"], row["content"])
        if key not in self._reviewed:
            self._reviewed[key] = cad.from_order(row, self.review_order)
        else:
            cad.source(json.loads(row["content"]))
        return self._reviewed[key]

    def load_order(self, target):
        with self.db() as con:
            row = self.subject(con, target)
        return self.reviewed_order(row)

    def subject(self, con, target):
        if self.require_target and not target.customer.strip():
            raise ToolError("跨客户查询须填写本轮原文中的 target.customer，不要读取上一单。")
        uid, generation = self.binding["uid"], self.binding["generation"]
        self.stale(con, self.binding)
        active = con.execute("SELECT * FROM drafts WHERE uid=? AND generation=? AND active=1",
                             (uid, generation)).fetchone()
        ref = agent.contextual_reference(target, self.text, active)
        if any(value not in self.text for value in (ref.customer, ref.door, ref.day)):
            raise ToolError("target.customer、门型、日期必须用本轮原话。")
        text = " ".join((ref.customer, ref.door, ref.day)) if ref.customer else self.text
        call = {"fields": [], "questions": [], "tool": {"name": "open", "target": ref.model_dump()}}
        plan = agent.plan(con, uid, generation, text, call, FIELDS, planned=True)
        if not plan.row:
            raise SelectionNeeded(plan)
        return plan.row

    def progress(self, call):
        with self.db() as con:
            row = self.subject(con, call.target)
            return {"progress": work.progress(con, self.binding["generation"], row)}

    def order(self, call):
        if any(k not in FIELDS for k in call.keys):
            raise ToolError("查询订单时只传表单允许的字段键名。")
        with self.db() as con:
            values = agent.fields(self.subject(con, call.target))
        keys = call.keys or ("door_type", "dw", "dh")
        return {"values": {k: str(values[k])[:100] for k in keys if k in values}}

    def quote(self, call):
        with self.db() as con:
            row = self.subject(con, call.target)
            previous = pricing.previous_for(con, row, json.loads(row["content"]))
            editable = pricing.editable_for(con, row, previous)
        context = pricing.context(editable) if editable else None
        return {"rows": context["rows"][:12] if context else []}

    def render(self, call):
        with self.db() as con:
            row = self.subject(con, call.target)
            state = con.execute("SELECT * FROM effects WHERE draft_id=?", (row["id"],)).fetchone()
        return {"previousMode": state["display"] if any(weixin_effect.task_ids(state).values()) else None}

    def assets(self, call):
        if not call.q.strip() or call.q not in self.text:
            raise ToolError("素材检索词须来自本轮原话。")
        with self.db() as con:
            self.stale(con, self.binding)
        assets = weixin_effect.render_db.list_assets(q=call.q, limit=5)
        return {"matches": [[self.snippet(a["name"])[:60], self.snippet(a["category"])[:24]] for a in assets]}

    def audit(self, call):
        with self.db() as con:
            plan = agent.Plan(self.subject(con, call.target))
            picks, items = audit.subjects(con, self.binding, plan)
        _, draft, task, issues, previous, paused, waiting = items[0]
        report = self.review_order(draft)
        if report.required:
            issues.append(report.required)
        elif not issues:
            issues.extend(audit.quote_checks(report.form, previous, paused))
        audit.verify(picks)
        return {"issues": [self.snippet(s) for s in issues[:8]], "pending": sorted(waiting),
                "hasQuote": bool(task.get("quote_status") == "已报价" or (previous and previous["quote_id"])),
                "unfinishedQuote": bool(paused and paused["payload"])}

    def recent_plans(self, call):
        self.resuming_plan = True
        with self.db() as con:
            row = self.subject(con, call.target)
            saved = cad.recent_plans(con, self.binding["generation"], row, call.group)
        results = []
        if saved:
            base = self.reviewed_order(row)
            for index, item in enumerate(saved, 1):
                version = replace(base, form={**base.form, **item["changes"]}, restored=True)
                results.append({"ref": self.store(version), "position": index, "formats": item["formats"],
                                **version.details()})
        return {"group": call.group, "versions": results}

    def recent_cad(self, call):
        with self.db() as con:
            row = self.subject(con, call.target)
            versions = con.execute("""SELECT turn,source,changes FROM cad_links
                WHERE generation=? AND draft_id=? AND expires>unixepoch() ORDER BY rowid DESC LIMIT 3""",
                (self.binding["generation"], row["id"])).fetchall()
        base = self.reviewed_order(row)
        results = []
        for entry in versions:
            if (entry["turn"], entry["source"]) != (base.turn, base.source):
                continue
            version = replace(base, form={**base.form, **json.loads(entry["changes"])}, restored=True)
            results.append({"ref": self.store(version), **version.details()})
        return {"versions": results}
