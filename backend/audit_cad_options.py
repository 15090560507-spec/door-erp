"""Read-only check of saved inputs; never edit orders or assume a file was printed."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from cad_options import TRIM_BLOCKS, normalize_cad_options


def risks(params):
    normalized = normalize_cad_options(params)
    for side, label in (("outer", "外包套"), ("inner", "内包套")):
        if not params.get("has_" + side, side == "outer"):
            continue
        style = params.get("trim_style_" + side)
        if style and style not in TRIM_BLOCKS:
            yield label
    for key, label in (("zmls", "正面拉手"), ("fmls", "反面拉手")):
        if params.get(key) != normalized.get(key):
            yield label


def audit(directory):
    tasks = json.loads((directory / "tasks_database.json").read_text(encoding="utf-8"))
    flagged = 0
    for task in tasks:
        labels = list(risks(task.get("params") or {}))
        if labels:
            flagged += 1
            print(f"请核对任务 {ascii(task['id'])}：{'、'.join(labels)}")
    print(f"已查 {len(tasks)} 个 ERP 任务，{flagged} 个存在旧版款式匹配风险。")
    drafts = directory / "weixin_intake.db"
    if drafts.is_file():
        with closing(sqlite3.connect(drafts.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            count = 0
            for (content,) in db.execute("SELECT content FROM drafts"):
                fields = json.loads(content)["fields"]
                if any(risks({field["key"]: field["value"] for field in fields})):
                    count += 1
            print(f"另有 {count} 份微信草稿含非标准款式写法。")
    print("只检查当前保存的参数，不改原单。历史出图请按原始需求复核、重新生成。")


if __name__ == "__main__":
    from config import DATA_DIR
    audit(Path(DATA_DIR))
