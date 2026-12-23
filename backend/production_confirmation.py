"""A-only production specifications, deliberately separate from drawing parameters."""
import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from auth import get_current_user
from config import DATA_DIR

Text = Annotated[str, Field(max_length=200)]
Surface = Literal["直丝", "乱丝"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Skin(Record):
    material: Text = ""
    thickness: Text = ""
    surface: Surface = "直丝"


class Leaf(Skin):
    composition: Text = "大板"


class Handle(Skin):
    style: Text = ""
    projection: Text = ""


class ProductionDetails(Record):
    trim: Skin = Field(default_factory=Skin)
    frame: Skin = Field(default_factory=Skin)
    skeleton_type: Literal["", "折弯骨架", "方管骨架"] = ""
    skeleton_thickness: Text = ""
    front: Leaf = Field(default_factory=Leaf)
    back: Leaf = Field(default_factory=Leaf)
    front_handle: Handle = Field(default_factory=Handle)
    back_handle: Handle = Field(default_factory=Handle)
    hinge_type: Text = ""
    hinge_surface: Surface = "直丝"
    lock_core_height: float = Field(default=1050, gt=0, le=10000, allow_inf_nan=False)
    reinforcement: str = Field(default="", max_length=4000)
    notes: str = Field(default="", max_length=4000)


class SaveConfirmation(Record):
    version: int = Field(ge=0)
    source_revision: str | None = Field(default=None, max_length=64)
    data: ProductionDetails


class ConfirmationStore:
    def __init__(self, path):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS documents (
                task_id TEXT PRIMARY KEY, version INTEGER NOT NULL, payload TEXT NOT NULL,
                updated_at TEXT NOT NULL, updated_by TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS revisions (
                task_id TEXT NOT NULL, version INTEGER NOT NULL, payload TEXT NOT NULL,
                updated_at TEXT NOT NULL, updated_by TEXT NOT NULL,
                PRIMARY KEY(task_id, version))""")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def document(row):
        payload = json.loads(row["payload"])
        return {"version": row["version"], "data": payload.get("data", payload),
                "source_revision": payload.get("source_revision"),
                "updated_at": row["updated_at"], "updated_by": row["updated_by"]}

    def get(self, task_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM documents WHERE task_id=?", (task_id,)).fetchone()
        return self.document(row) if row else None

    def save(self, task_id, request, uid):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT version FROM documents WHERE task_id=?", (task_id,)).fetchone()
            current = row["version"] if row else 0
            if current != request.version:
                raise HTTPException(409, "生产确认单已在其他页面更新。请保留当前修改，重新载入后核对再保存。")
            version = current + 1
            timestamp = datetime.now(timezone.utc).isoformat()
            payload = json.dumps({"data": request.data.model_dump(mode="json"),
                                  "source_revision": request.source_revision}, ensure_ascii=False)
            values = (task_id, version, payload, timestamp, uid)
            db.execute("INSERT OR REPLACE INTO documents VALUES (?,?,?,?,?)", values)
            db.execute("INSERT INTO revisions VALUES (?,?,?,?,?)", values)
        return {"version": version, "data": request.data.model_dump(mode="json"),
                "updated_at": timestamp, "updated_by": uid}


store = ConfirmationStore(os.path.join(DATA_DIR, "production_confirmations.db"))
task_repository = None
router = APIRouter(prefix="/api/production-confirmations", tags=["production-confirmations"])


def configure_task_repository(repository):
    global task_repository
    task_repository = repository


def require_account_a(user=Depends(get_current_user)):
    if user.get("uid") != "A":
        raise HTTPException(403, "仅账号A可访问生产确认单")
    return user


def source_task(task_id):
    if task_repository is None:
        raise HTTPException(503, "图纸服务尚未就绪")
    task = task_repository.get_task(task_id)
    if not task:
        raise HTTPException(404, "关联图纸不存在或已删除")
    return task


def first_draft(task):
    params = task.get("params") or {}
    data = ProductionDetails()
    data.front_handle.style = str(params.get("zmls") or "")[:200]
    data.back_handle.style = str(params.get("fmls") or "")[:200]
    data.hinge_type = str(params.get("sel_hys") or "")[:200]
    try:
        height = float(params.get("lock_core_height", 1050))
        if 0 < height <= 10000:
            data.lock_core_height = height
    except (TypeError, ValueError):
        pass
    # Drawing material often encodes thickness; never infer physical skin material from it.
    return {"version": 0, "data": data.model_dump(mode="json"), "updated_at": None, "updated_by": None}


def summary(task):
    return {key: task.get(key, "") for key in ("id", "customer", "project", "door_type", "size")}


def drawing_revision(task):
    params = json.dumps(task.get("params") or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(params.encode()).hexdigest()


@router.get("/{task_id}")
def get_confirmation(task_id: str, response: Response, user=Depends(require_account_a)):
    response.headers["Cache-Control"] = "private, no-store"
    task = source_task(task_id)
    document = store.get(task_id) or first_draft(task)
    current = drawing_revision(task)
    previous = document.pop("source_revision", None)
    return {"task": summary(task), "document": document, "source_revision": current,
            "source_status": ("new" if not document["version"] else "unknown" if not previous
                              else "current" if previous == current else "changed")}


@router.put("/{task_id}")
def save_confirmation(task_id: str, request: SaveConfirmation, response: Response, user=Depends(require_account_a)):
    response.headers["Cache-Control"] = "private, no-store"
    task = source_task(task_id)
    current = drawing_revision(task)
    if request.source_revision is not None and current != request.source_revision:
        raise HTTPException(409, "关联图纸在编辑期间已更新。请保留当前修改，重新载入并核对图纸。")
    document = store.save(task_id, request, user["uid"])
    return {"task": summary(task), "document": document, "source_revision": current,
            "source_status": "current" if request.source_revision else "unknown"}
