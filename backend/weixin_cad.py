"""Version-bound, owner-only CAD handoff. Only the ERP renderer gets the complete form."""
import json
import re
import secrets
import time
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Protocol
import unicodedata

from cn2an import cn2an
from fastapi import HTTPException

from door_intake import CHOICES, DIMENSIONS, FIELDS, clean_value
from erp_agent import ToolError
import weixin_tasks as tasks


class DrawingExecutor(Protocol):
    """A local CAD engine or a future authenticated worker. Never accept commands or paths."""
    def export_dxf(self, form: dict) -> bytes: ...
    def preview(self, form: dict) -> bytes: ...


@dataclass(frozen=True)
class Version:
    row_id: str
    turn: int
    source: str
    original: dict
    form: dict
    summary: str = ""
    total: int | float | None = None
    restored: bool = False
    trial: dict | None = None

    def changes(self):
        return {k: v for k, v in self.form.items() if self.original.get(k) != v}

    def details(self):
        form = self.form
        width, height = ("light_w", "light_h") if form.get("use_light_size") else ("dw", "dh")
        size = ("见光" if form.get("use_light_size") else "门框") + f" {form[width]} × {form[height]} mm"
        differences = [f"{FIELDS[k]}：{self.original.get(k) or '未填'} → {v}"
                       for k, v in self.changes().items() if k in FIELDS]
        return {"customer": form["dhdw"], "door": form["door_type"], "size": size, "changes": differences}


def source(draft):
    if not draft.get("taskId"):
        return ""
    task = tasks.catalog().get(draft["taskId"])
    if not task:
        raise HTTPException(409, "原图纸已删除。")
    version = tasks.version(task)
    if version != (draft.get("erpVersion") or draft.get("linkedVersion")):
        raise HTTPException(409, "原图纸已修改，需重新读单。")
    return version


def from_order(row, review_order):
    draft = json.loads(row["content"])
    report = review_order(draft)
    if report.required:
        raise ToolError(report.required[:400])
    return Version(row["id"], draft["turn"], source(draft), report.form, report.form)


MEASURE = re.compile(
    r"(?<![\d.])(\d{1,6}(?:\.\d{1,5})?|[零〇一二两三四五六七八九十百千万点]{1,16})"
    r"(?![\d.])\s*(毫米|厘米|公分|米|mm|cm|m(?![a-z0-9])|元|平方|/平|樘|套|号色)?", re.I)


def dimensions_in(text):
    """Validate magnitudes independently of how the model phrased the edit."""
    factors = {"米": 1000, "m": 1000, "公分": 10, "厘米": 10, "cm": 10, "毫米": 1, "mm": 1}
    for raw, unit in MEASURE.findall(unicodedata.normalize("NFKC", text)):
        if unit and unit.lower() not in factors:
            continue
        if not raw.isascii():
            if not unit:
                continue
            try:
                raw = str(cn2an(raw, "normal"))
            except (ValueError, KeyError, IndexError):
                continue
        yield Decimal(raw) * factors.get(unit.lower(), 1)


def revise(version, changes, text, review):
    if not changes:
        return version
    fields = []
    for key, supplied in changes.items():
        if key not in DIMENSIONS | CHOICES.keys() | {"ys", "zmks", "fmks", "zmls", "fmls", "fingerprint_lock",
                                                    "glass_spec", "trim_style_outer", "trim_style_inner"}:
            raise ToolError("该字段不能用于 CAD 临时方案。原单修改需另行预览和确认。")
        if isinstance(supplied, dict):
            offset = supplied.get("add")
            origin = version.form.get(key)
            if (set(supplied) != {"add"} or key not in DIMENSIONS or type(offset) is not int
                    or not re.fullmatch(r"\d+(?:\.0+)?", str(origin))):
                raise ToolError("相对调整仅适用于已有的毫米尺寸，add 为带正负号的整数。")
            value = clean_value(key, int(float(origin)) + offset)
            evidence = abs(offset)
        else:
            value = clean_value(key, supplied)
            evidence = value
        if key in DIMENSIONS:
            grounded = evidence in dimensions_in(text)
        else:
            grounded = bool(evidence and evidence in text)
        if value is None or not grounded:
            raise ToolError(f"{FIELDS[key]}缺少明确依据，请使用本轮原话的值或追问。")
        fields.append({"key": key, "value": value})
    report = review(fields, [], base=version.form)
    if report.required:
        raise ToolError(report.required[:400])
    if any(str(report.form.get(i["key"])) != str(i["value"]) for i in fields):
        raise ToolError("表单联动后与所需修改不一致，请核对尺寸模式或门型。")
    if report.form.get("use_light_size") and changes.keys() & {"dw", "dh"}:
        raise ToolError("该单按见光尺寸录入，请核对要调整的见光宽高。")
    return replace(version, form=report.form, summary="", total=None, trial=None)


def prepare(row, changes, text, review_order, review):
    return revise(from_order(row, review_order), changes, text, review)


def describe(version):
    info = version.details()
    header = " · ".join((info["customer"], info["door"], info["size"]))
    return "\n".join([header, *info["changes"], "临时方案，未改原单。" if info["changes"] else "按原图纸参数。"])


def cleanup(con, now):
    con.execute("""DELETE FROM cad_links WHERE expires<=? OR NOT EXISTS (
        SELECT 1 FROM drafts d JOIN bindings b ON d.generation=b.generation AND d.uid=b.uid
        WHERE d.id=cad_links.draft_id AND d.generation=cad_links.generation
        AND json_extract(d.content,'$.turn')=cad_links.turn)""", (now,))
    con.execute("""DELETE FROM agent_plans WHERE expires<=? OR NOT EXISTS (
        SELECT 1 FROM drafts d JOIN bindings b ON d.generation=b.generation AND d.uid=b.uid
        WHERE d.id=agent_plans.draft_id AND d.generation=agent_plans.generation
        AND json_extract(d.content,'$.turn')=agent_plans.turn)""", (now,))


def remember_plans(con, generation, outputs):
    """Keep only delivered differences, in display order. Never persist model refs, images or quote payloads."""
    groups = {}
    for version, kind in outputs:
        key = (generation, version.row_id, version.turn, version.source)
        items = groups.setdefault(key, [])
        changes = version.changes()
        item = next((entry for entry in items if entry["changes"] == changes and kind not in entry["formats"]), None)
        if not item:
            item = {"changes": changes, "formats": []}
            items.append(item)
        item["formats"].append(kind)
    for key, items in groups.items():
        con.execute("INSERT INTO agent_plans VALUES (?,?,?,?,?,?)",
                    (*key, json.dumps(items, ensure_ascii=False), int(time.time()) + 3600))
        con.execute("""DELETE FROM agent_plans WHERE rowid IN (
            SELECT rowid FROM agent_plans WHERE generation=? AND draft_id=?
            ORDER BY rowid DESC LIMIT -1 OFFSET 3)""", key[:2])


def recent_plans(con, generation, row, group):
    draft = json.loads(row["content"])
    saved = con.execute("""SELECT variants FROM agent_plans
        WHERE generation=? AND draft_id=? AND turn=? AND source=? AND expires>unixepoch()
        ORDER BY rowid DESC LIMIT 1 OFFSET ?""",
        (generation, row["id"], draft["turn"], source(draft), group - 1)).fetchone()
    return json.loads(saved["variants"]) if saved else []


def sheet_version(row, job, review_order):
    """Resolve only a server-issued proposal. An arbitrary model patch is never a sheet ticket."""
    saved = json.loads(job["payload"])
    base = from_order(row, review_order)
    if (base.row_id, base.turn, base.source) != (job["draft_id"], job["turn"], saved["source"]):
        raise HTTPException(409, "方案所用图纸已变化，请重新核对。")
    return replace(base, form={**base.form, **saved["changes"]})


def validate(con, binding, version):
    row = con.execute("SELECT content FROM drafts WHERE id=? AND uid=? AND generation=?",
                      (version.row_id, binding["uid"], binding["generation"])).fetchone()
    draft = json.loads(row["content"]) if row else {}
    if draft.get("turn") != version.turn or source(draft) != version.source:
        raise HTTPException(409, "图纸已变化，请重新核对。")


def issue(con, binding, version, home):
    validate(con, binding, version)
    key = secrets.token_hex(16)
    con.execute("INSERT INTO cad_links VALUES (?,?,?,?,?,?,?)", (
        key, binding["generation"], version.row_id, version.turn, version.source,
        json.dumps(version.changes(), ensure_ascii=False), int(time.time()) + 1800))
    return f"CAD 源文件（DXF）· 登录后预览和下载，30 分钟内有效\n{home}?wx=dxf-{key}"


def resolve(con, uid, key):
    row = con.execute("""SELECT c.*, d.content FROM cad_links c JOIN drafts d ON d.id=c.draft_id
        JOIN bindings b ON b.generation=c.generation AND b.uid=d.uid
        WHERE c.id=? AND b.uid=? AND d.generation=c.generation AND c.expires>?
        AND c.turn=json_extract(d.content,'$.turn')""", (key, uid, int(time.time()))).fetchone()
    if not row:
        raise HTTPException(404, "下载已失效或不是当前账号的图纸。")
    draft = json.loads(row["content"])
    if source(draft) != row["source"]:
        raise HTTPException(409, "图纸版本已变化，请重新申请。")
    return draft, json.loads(row["changes"])


def fetch(db, uid, key, review_order, executor: DrawingExecutor, kind):
    with db() as con:
        draft, changes = resolve(con, uid, key)
    report = review_order(draft)
    if report.required:
        raise HTTPException(409, "该图纸参数需重新核对。")
    form = {**report.form, **changes}
    if kind == "dxf":
        result = executor.export_dxf(form)
    elif kind == "preview":
        result = executor.preview(form)
    else:
        result = Version("", draft["turn"], "", report.form, form).details()
    # A web edit or unbind during slow CAD generation invalidates the result, too.
    with db() as con:
        resolve(con, uid, key)
    return result
