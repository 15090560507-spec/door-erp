import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from config import BACKUP_DIR, DATA_DIR
from database import backup_file_before_replace
from .models import ProviderCapabilities
from .asset_categories import canonical_asset_category


RENDER_DB_DIR = os.path.join(DATA_DIR, "render")
MODEL_CONFIGS_FILE = os.path.join(RENDER_DB_DIR, "model_configs.json")
ASSETS_FILE = os.path.join(RENDER_DB_DIR, "assets.json")
TASKS_FILE = os.path.join(RENDER_DB_DIR, "tasks.json")
LINE_ART_EXTRACTIONS_FILE = os.path.join(RENDER_DB_DIR, "line_art_extractions.json")
SEGMENTATIONS_FILE = os.path.join(RENDER_DB_DIR, "segmentations.json")
RENDER_BACKUP_DIR = os.path.join(BACKUP_DIR, "render")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _thread_id(record: dict) -> str:
    return (record.get("chat") or {}).get("threadId") or record.get("threadId") or record["id"]


class JsonTable:
    def __init__(self, file_path: str, default: Any):
        self.file_path = file_path
        self.default = default
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        os.makedirs(RENDER_BACKUP_DIR, exist_ok=True)
        if not os.path.exists(file_path):
            self._save_unlocked(default)

    def load(self):
        with self._lock:
            return self._load_unlocked()

    def save(self, value):
        with self._lock:
            self._save_unlocked(value)

    def update(self, mutator):
        with self._lock:
            value = self._load_unlocked()
            result = mutator(value)
            self._save_unlocked(value)
            return result

    def _load_unlocked(self):
        try:
            with open(self.file_path, "r", encoding="utf-8") as handle:
                return json.load(handle)
        except Exception:
            return self.default.copy() if isinstance(self.default, dict) else list(self.default)

    def _save_unlocked(self, value):
        folder = os.path.dirname(self.file_path) or "."
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(value, handle, ensure_ascii=False, indent=2)
            backup_file_before_replace(self.file_path, RENDER_BACKUP_DIR)
            os.replace(tmp, self.file_path)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


class RenderDatabase:
    def __init__(self):
        self.model_configs = JsonTable(MODEL_CONFIGS_FILE, [])
        self.assets = JsonTable(ASSETS_FILE, [])
        self.tasks = JsonTable(TASKS_FILE, [])
        self.answers = JsonTable(os.path.join(RENDER_DB_DIR, "answers.json"), {})
        self.conversations = JsonTable(os.path.join(RENDER_DB_DIR, "conversations.json"), {})
        self.line_art_extractions = JsonTable(LINE_ART_EXTRACTIONS_FILE, [])
        self.segmentations = JsonTable(SEGMENTATIONS_FILE, [])
        self._ensure_default_config()

    def list_model_configs(self, include_disabled: bool = False) -> list[dict]:
        items = self.model_configs.load()
        if not include_disabled:
            items = [item for item in items if item.get("enabled", True)]
        return [_public_config(item) for item in items]

    def get_model_config(self, config_id: str, include_secret: bool = False) -> dict | None:
        for item in self.model_configs.load():
            if item.get("id") == config_id:
                return dict(item) if include_secret else _public_config(item)
        return None

    def create_model_config(self, data: dict) -> dict:
        now = utc_now_iso()
        item = {
            "id": uuid.uuid4().hex[:12],
            "name": data.get("name", "").strip(),
            "provider": data.get("provider", "image2_proxy"),
            "baseUrl": data.get("baseUrl", "").strip(),
            "apiKey": data.get("apiKey", "").strip(),
            "model": data.get("model", "").strip(),
            "responseModel": data.get("responseModel", "").strip(),
            "endpoint": data.get("endpoint", "/images/edits").strip() or "/images/edits",
            "apiType": data.get("apiType", "openai_images_edits"),
            "capabilities": _capabilities_dict(data.get("capabilities")),
            "defaultSize": data.get("defaultSize", "original"),
            "timeoutSeconds": int(data.get("timeoutSeconds", 180) or 180),
            "enabled": bool(data.get("enabled", True)),
            "createdAt": now,
            "updatedAt": now,
        }

        def mutate(items):
            items.append(item)
            return _public_config(item)

        return self.model_configs.update(mutate)

    def update_model_config(self, config_id: str, patch: dict) -> dict | None:
        def mutate(items):
            for item in items:
                if item.get("id") != config_id:
                    continue
                for key, value in patch.items():
                    if value is None:
                        continue
                    if key == "apiKey" and value == "":
                        continue
                    item[key] = _capabilities_dict(value) if key == "capabilities" else value
                item["updatedAt"] = utc_now_iso()
                return _public_config(item)
            return None

        return self.model_configs.update(mutate)

    def list_assets(self, category: str = "", q: str = "", favorite: bool | None = None, limit: int = 60, offset: int = 0) -> list[dict]:
        query = q.strip().lower()
        items = [item for item in self.assets.load() if item.get("active", True)]
        if category:
            expected = canonical_asset_category(category)
            items = [item for item in items if canonical_asset_category(item.get("category", "")) == expected]
        if favorite is not None:
            items = [item for item in items if bool(item.get("favorite")) is favorite]
        if query:
            items = [
                item for item in items
                if query in " ".join([item.get("name", ""), item.get("category", ""), canonical_asset_category(item.get("category", "")), " ".join(item.get("tags", [])), item.get("remark", "")]).lower()
            ]
        sorted_items = sorted(items, key=lambda item: item.get("updatedAt", ""), reverse=True)
        safe_offset = max(0, int(offset or 0))
        safe_limit = min(200, max(1, int(limit or 60)))
        return sorted_items[safe_offset:safe_offset + safe_limit]

    def get_asset(self, asset_id: str) -> dict | None:
        for item in self.assets.load():
            if item.get("id") == asset_id and item.get("active", True):
                return dict(item)
        return None

    def create_asset(self, data: dict) -> dict:
        now = utc_now_iso()
        item = {
            "id": uuid.uuid4().hex[:12],
            "name": data.get("name", "").strip() or data.get("originalName", "素材"),
            "category": data.get("category", "其他") or "其他",
            "filePath": data.get("filePath", ""),
            "thumbnailPath": data.get("thumbnailPath", ""),
            "url": data.get("url", ""),
            "thumbnailUrl": data.get("thumbnailUrl", data.get("url", "")),
            "tags": data.get("tags", []),
            "remark": data.get("remark", ""),
            "favorite": bool(data.get("favorite", False)),
            "active": True,
            "createdAt": now,
            "updatedAt": now,
        }
        return self.assets.update(lambda items: items.append(item) or item)

    def update_asset(self, asset_id: str, patch: dict) -> dict | None:
        def mutate(items):
            for item in items:
                if item.get("id") != asset_id:
                    continue
                for key in ["name", "category", "tags", "remark", "favorite"]:
                    if key in patch and patch[key] is not None:
                        item[key] = patch[key]
                item["updatedAt"] = utc_now_iso()
                return item
            return None

        return self.assets.update(mutate)

    def delete_asset(self, asset_id: str) -> bool:
        def mutate(items):
            for item in items:
                if item.get("id") == asset_id:
                    item["active"] = False
                    item["updatedAt"] = utc_now_iso()
                    return True
            return False

        return self.assets.update(mutate)

    def conversation_history(self, uid: str, key: str = ""):
        # Drawings are shared by the ERP, but questions and sidebar changes
        # belong to one user. Deleting a conversation never deletes a drawing.
        prefs = self.conversations.load().get(uid, {})
        groups = {}
        for records, kind in ((self.tasks.load(), "tasks"), (self.answers.load().get(uid, []), "answers")):
            for record in records:
                thread = _thread_id(record)
                if (key and thread != key) or prefs.get(thread, {}).get("deleted"):
                    continue
                groups.setdefault(thread, {"tasks": [], "answers": []})[kind].append(record)
        if key:
            turns = groups.get(key)
            if turns:
                turns["tasks"] = [_task_defaults(t) for t in turns["tasks"]]
            return turns
        summaries = []
        for thread, turns in groups.items():
            rows = sorted(turns["tasks"] + turns["answers"], key=lambda item: item["createdAt"])
            first = rows[0]
            image_task = next((r for r in reversed(rows) if "question" not in r), {})
            images = image_task.get("images") or []
            title = (first.get("chat") or {}).get("message") or first.get("question") or first.get("prompt")
            summaries.append({
                "id": thread, "title": (title or "历史效果图")[:100],
                "updatedAt": rows[-1]["createdAt"], "count": len(rows),
                "src": images[0]["src"] if images else "", "status": image_task.get("status", ""),
                **prefs.get(thread, {}),
            })
        return sorted(summaries, key=lambda item: item["updatedAt"], reverse=True)

    def change_conversation(self, uid: str, key: str, patch: dict):
        return self.change_conversations(uid, [key], patch)

    def change_conversations(self, uid: str, keys: list[str], patch: dict) -> bool:
        # Validate the entire selection against shared drawings and this user's
        # own answers, without materializing a full conversation per checkbox.
        selected = set(keys)
        if not selected or "" in selected:
            return False
        missing = selected.difference(_thread_id(item) for item in self.tasks.load())
        if missing:
            missing.difference_update(_thread_id(item) for item in self.answers.load().get(uid, []))
        if missing:
            return False

        def mutate(users):
            prefs = users.setdefault(uid, {})
            if not patch.get("deleted") and any(prefs.get(key, {}).get("deleted") for key in selected):
                return False
            for key in selected:
                if patch.get("deleted"):
                    prefs[key] = {"deleted": True}
                else:
                    prefs.setdefault(key, {}).update(patch)
            return True

        return self.conversations.update(mutate)

    def list_answers(self, uid: str, thread_id: str = "") -> list[dict]:
        records = self.answers.load().get(uid, [])
        if thread_id:
            records = [item for item in records if item["threadId"] == thread_id]
        return records[-100:]

    def save_answer(self, uid: str, answer: dict) -> dict:
        def append(users):
            users.setdefault(uid, []).append(answer)
            return answer
        return self.answers.update(append)

    def create_task(self, data: dict) -> dict:
        now = utc_now_iso()
        item = {
            "id": uuid.uuid4().hex[:12],
            "status": "pending",
            "modelConfigId": data.get("modelConfigId"),
            "modelConfigSnapshot": data.get("modelConfigSnapshot", {}),
            "prompt": data.get("prompt", ""),
            "chat": data.get("chat"),
            "size": data.get("size", "original"),
            "count": int(data.get("count", 1) or 1),
            "files": data.get("files", []),
            "selectedAssetIds": data.get("selectedAssetIds", []),
            "renderMode": data.get("renderMode", "quick"),
            "sourceType": data.get("sourceType", "image"),
            "sourceSide": data.get("sourceSide", "front"),
            "sourceTaskId": data.get("sourceTaskId", ""),
            "referenceBindings": data.get("referenceBindings", {}),
            "segmentation": data.get("segmentation", {}),
            "componentLayers": data.get("componentLayers", {}),
            "geometryManifest": data.get("geometryManifest"),
            "geometryValidation": data.get("geometryValidation"),
            "compositeImage": data.get("compositeImage"),
            "psdStatus": data.get("psdStatus", "not_requested"),
            "psdFile": data.get("psdFile"),
            "images": [],
            "errorType": "",
            "errorMessage": "",
            "upstreamRawError": "",
            "raw": None,
            "createdAt": now,
            "startedAt": "",
            "finishedAt": "",
        }
        return self.tasks.update(lambda items: items.append(item) or item)

    def update_task(self, task_id: str, patch: dict) -> dict | None:
        def mutate(items):
            for item in items:
                if item.get("id") == task_id:
                    item.update(patch)
                    return item
            return None

        return self.tasks.update(mutate)

    def get_task(self, task_id: str) -> dict | None:
        for item in self.tasks.load():
            if item.get("id") == task_id:
                return _task_defaults(item)
        return None

    def delete_task(self, task_id: str) -> bool:
        def mutate(items):
            original_len = len(items)
            items[:] = [item for item in items if item.get("id") != task_id]
            return len(items) != original_len

        return self.tasks.update(mutate)

    def list_tasks(self, limit: int = 30, source_task_id: str = "") -> list[dict]:
        items = self.tasks.load()
        if source_task_id:
            items = [item for item in items if item.get("sourceTaskId") == source_task_id]
        return [_task_defaults(item) for item in sorted(items, key=lambda item: item.get("createdAt", ""), reverse=True)[:limit]]

    def create_line_art_extraction(self, data: dict) -> dict:
        now = utc_now_iso()
        item = {
            "id": uuid.uuid4().hex[:12],
            "sourcePath": data.get("sourcePath", ""),
            "sourceUrl": data.get("sourceUrl", ""),
            "originalSourcePath": data.get("originalSourcePath", data.get("sourcePath", "")),
            "originalSourceUrl": data.get("originalSourceUrl", data.get("sourceUrl", "")),
            "sourceWidth": int(data.get("sourceWidth", 0) or 0),
            "sourceHeight": int(data.get("sourceHeight", 0) or 0),
            "rotation": int(data.get("rotation", 0) or 0),
            "front": data.get("front", {}),
            "back": data.get("back", {}),
            "reviewRequired": bool(data.get("reviewRequired", False)),
            "warnings": data.get("warnings", []),
            "createdAt": now,
            "updatedAt": now,
        }
        return self.line_art_extractions.update(lambda items: items.append(item) or item)

    def get_line_art_extraction(self, extraction_id: str) -> dict | None:
        for item in self.line_art_extractions.load():
            if item.get("id") == extraction_id:
                return dict(item)
        return None

    def update_line_art_extraction(self, extraction_id: str, patch: dict) -> dict | None:
        def mutate(items):
            for item in items:
                if item.get("id") == extraction_id:
                    item.update(patch)
                    item["updatedAt"] = utc_now_iso()
                    return item
            return None

        return self.line_art_extractions.update(mutate)

    def create_segmentation(self, data: dict) -> dict:
        now = utc_now_iso()
        item = {
            "id": uuid.uuid4().hex[:12],
            "source": data.get("source", {}),
            "masks": data.get("masks", {}),
            "overlay": data.get("overlay", {}),
            "confidence": float(data.get("confidence", 0) or 0),
            "confirmed": bool(data.get("confirmed", False)),
            "warnings": data.get("warnings", []),
            "createdAt": now,
            "updatedAt": now,
        }
        return self.segmentations.update(lambda items: items.append(item) or item)

    def get_segmentation(self, segmentation_id: str) -> dict | None:
        for item in self.segmentations.load():
            if item.get("id") == segmentation_id:
                return dict(item)
        return None

    def update_segmentation(self, segmentation_id: str, patch: dict) -> dict | None:
        def mutate(items):
            for item in items:
                if item.get("id") == segmentation_id:
                    item.update(patch)
                    item["updatedAt"] = utc_now_iso()
                    return item
            return None
        return self.segmentations.update(mutate)

    def _ensure_default_config(self):
        if self.model_configs.load():
            return
        self.create_model_config({
            "name": "默认 Image2 中转站",
            "provider": "image2_proxy",
            "baseUrl": "",
            "apiKey": "",
            "model": "",
            "endpoint": "/images/edits",
            "apiType": "openai_images_edits",
            "capabilities": ProviderCapabilities().model_dump(),
            "defaultSize": "original",
            "timeoutSeconds": 180,
            "enabled": False,
        })


def _public_config(item: dict) -> dict:
    public = dict(item)
    public.pop("apiKey", None)
    public["hasApiKey"] = bool(item.get("apiKey"))
    return public


def _capabilities_dict(value) -> dict:
    if isinstance(value, ProviderCapabilities):
        return value.model_dump()
    if isinstance(value, dict):
        return ProviderCapabilities(**value).model_dump()
    return ProviderCapabilities().model_dump()


render_db = RenderDatabase()


def _task_defaults(item: dict) -> dict:
    task = dict(item)
    task.setdefault("renderMode", "quick")
    task.setdefault("sourceType", "image")
    task.setdefault("sourceSide", "front")
    task.setdefault("sourceTaskId", "")
    task.setdefault("referenceBindings", {})
    task.setdefault("segmentation", {})
    task.setdefault("componentLayers", {})
    task.setdefault("geometryManifest", None)
    task.setdefault("geometryValidation", None)
    task.setdefault("compositeImage", task.get("images", [None])[0] if task.get("images") else None)
    task.setdefault("psdStatus", "not_requested")
    task.setdefault("psdFile", None)
    return task
