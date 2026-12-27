"""
报价系统数据库层
包含: AccessoryDatabaseManager, QuoteDatabaseManager, AiConfigManager
使用本地 JSON 文件进行数据持久化，遵循与 database.py 相同的安全模式（原子写入、自动备份）。
"""
import json
import os
import tempfile
import threading
import copy
import math
from datetime import datetime, timezone
from typing import Dict, List, Optional

from config import (
    ACCESSORIES_DB_FILE, QUOTES_DB_FILE, AI_CONFIG_FILE,
    ACCESSORIES_BACKUP_DIR, QUOTES_BACKUP_DIR,
)
from database import backup_file_before_replace
from quote_quantities import quote_door_quantity


ACCESSORY_EXTRA_FIELDS = ("priceType", "priceMode", "frontStyle", "backStyle")


def _normalize_accessory(data: Dict, accessory_id: int) -> Dict:
    accessory = {
        "id": accessory_id,
        "name": data.get("name", ""),
        "category": data.get("category", ""),
        "model": data.get("model", ""),
        "keywords": data.get("keywords", ""),
        "unit": data.get("unit", ""),
        "unitPrice": float(data.get("unitPrice", 0) or 0),
        "remark": data.get("remark", ""),
        "active": 1,
    }
    for field in ACCESSORY_EXTRA_FIELDS:
        accessory[field] = data.get(field, "")
    return accessory


# ===================== 配件数据库管理 =====================
class AccessoryDatabaseManager:
    """管理 data/accessories_database.json - 门业配件/材料清单"""

    def __init__(self, file_path: str = ACCESSORIES_DB_FILE, backup_dir: str = ACCESSORIES_BACKUP_DIR):
        self.file_path = file_path
        self.backup_dir = backup_dir
        self._lock = threading.Lock()
        os.makedirs(backup_dir, exist_ok=True)

        if not os.path.exists(self.file_path):
            seed_data = [
                {"id": 1, "name": "0.8厚钢铜蚀刻子母门", "category": "铜门", "model": "ZMM-08", "keywords": "子母门,铜门,蚀刻,0.8", "unit": "m2", "unitPrice": 1680, "remark": "示例数据，可删除或修改", "active": 1},
                {"id": 2, "name": "铜门拉手A款", "category": "五金", "model": "LS-A", "keywords": "拉手,把手,五金", "unit": "套", "unitPrice": 280, "remark": "示例数据，可删除或修改", "active": 1},
                {"id": 3, "name": "门锁B款", "category": "五金", "model": "MS-B", "keywords": "门锁,锁具,五金", "unit": "套", "unitPrice": 360, "remark": "示例数据，可删除或修改", "active": 1},
            ]
            self._atomic_save(seed_data)

    # ---------- 公开 API ----------

    def search(self, query: str) -> List[Dict]:
        """按名称/类别/型号/关键词搜索，仅返回有效配件，最新在前，最多 30 条"""
        with self._lock:
            items = self._load_unlocked()
            q = (query or "").strip().lower()
            if not q:
                active = [it for it in items if it.get("active", 0) == 1]
                active.reverse()
                return active[:30]
            results = []
            for it in items:
                if it.get("active", 0) != 1:
                    continue
                haystack = " ".join([
                    it.get("name", ""),
                    it.get("category", ""),
                    it.get("model", ""),
                    it.get("keywords", ""),
                    it.get("priceType", ""),
                    it.get("priceMode", ""),
                    it.get("frontStyle", ""),
                    it.get("backStyle", ""),
                ]).lower()
                if q in haystack:
                    results.append(it)
            results.reverse()
            return results[:30]

    def get_all(self) -> List[Dict]:
        """返回所有有效配件"""
        with self._lock:
            items = self._load_unlocked()
            return [it for it in items if it.get("active", 0) == 1]

    def get_by_id(self, accessory_id: int) -> Optional[Dict]:
        """按 id 返回有效配件。"""
        with self._lock:
            items = self._load_unlocked()
            for item in items:
                if item.get("id") == accessory_id and item.get("active", 0) == 1:
                    return dict(item)
            return None

    def add(self, data: Dict) -> Dict:
        """新增配件，自动递增 id，active=1"""
        with self._lock:
            items = self._load_unlocked()
            max_id = max((it.get("id", 0) for it in items), default=0)
            accessory = _normalize_accessory(data, max_id + 1)
            items.append(accessory)
            self._atomic_save(items)
            return accessory

    def soft_delete(self, accessory_id: int):
        """软删除：将 active 置为 0"""
        with self._lock:
            items = self._load_unlocked()
            found = False
            for it in items:
                if it.get("id") == accessory_id:
                    it["active"] = 0
                    found = True
                    break
            if not found:
                raise ValueError(f"配件不存在: {accessory_id}")
            self._atomic_save(items)

    def import_batch(self, items: List[Dict]) -> int:
        """批量导入配件列表，自动分配 id，返回导入数量"""
        with self._lock:
            existing = self._load_unlocked()
            max_id = max((it.get("id", 0) for it in existing), default=0)
            count = 0
            for data in items:
                name = str(data.get("name", "")).strip()
                category = str(data.get("category", "")).strip()
                if not name:
                    continue
                matched = next(
                    (
                        it for it in existing
                        if it.get("active", 0) == 1
                        and str(it.get("name", "")).strip() == name
                        and str(it.get("category", "")).strip() == category
                    ),
                    None,
                )
                if matched:
                    matched.update(_normalize_accessory(data, matched.get("id", 0)))
                else:
                    max_id += 1
                    existing.append(_normalize_accessory(data, max_id))
                count += 1
            self._atomic_save(existing)
            return count

    # ---------- 内部方法 ----------

    def _load_unlocked(self) -> List[Dict]:
        """内部读取（调用方必须持锁）"""
        try:
            with open(self.file_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return []

    def _atomic_save(self, data: List[Dict]):
        """原子写入：先写临时文件再原子替换（需在锁内调用），写入前自动备份"""
        dirname = os.path.dirname(self.file_path) or "."
        os.makedirs(dirname, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dirname, suffix=".json")
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            backup_file_before_replace(self.file_path, self.backup_dir)
            os.replace(tmp, self.file_path)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


# ===================== 报价单数据库管理 =====================
class QuoteDatabaseManager:
    """管理 data/quotes_database.json - 报价单"""

    def __init__(self, file_path: str = QUOTES_DB_FILE, backup_dir: str = QUOTES_BACKUP_DIR):
        self.file_path = file_path
        self.backup_dir = backup_dir
        self._lock = threading.Lock()
        os.makedirs(backup_dir, exist_ok=True)

        if not os.path.exists(self.file_path):
            self._atomic_save([])

    # ---------- 公开 API ----------

    def get_all(self, limit: int = 50) -> List[Dict]:
        """返回报价单列表（不含明细），最新在前"""
        return self.get_page(limit=limit)["quotes"]

    def get_page(self, limit: int = 50, offset: int = 0, q: str = "", quote_date: str = "") -> Dict:
        """Search the complete collection before selecting lightweight summaries."""
        if not 1 <= limit <= 200 or offset < 0:
            raise ValueError("Invalid quote pagination")
        query = (q or "").strip().casefold()

        def matches(quote: Dict) -> bool:
            if quote_date and quote.get("quoteDate") != quote_date:
                return False
            if not query:
                return True
            values = [quote.get(key, "") for key in ("id", "customerName", "projectName")]
            items = list(quote.get("items") or [])
            for group in quote.get("doorGroups") or []:
                values.append(group.get("groupName", ""))
                items.extend(group.get("items") or [])
            for item in items:
                values.extend(item.get(key, "") for key in ("productName", "width", "height"))
                width, height = item.get("width"), item.get("height")
                if width is not None and height is not None:
                    values.append(f"{width} x {height}")
                    try:
                        values.append(f"{float(width):g} x {float(height):g}")
                    except (TypeError, ValueError):
                        pass
            return query in " ".join(str(value) for value in values if value is not None).casefold()

        def is_positive(value) -> bool:
            try:
                return float(value or 0) > 0
            except (TypeError, ValueError):
                return False

        def has_complete_dimensions(item: Dict) -> bool:
            return is_positive(item.get("width")) and is_positive(item.get("height"))

        def has_area_unit(item: Dict) -> bool:
            unit = str(item.get("unit") or "").strip().lower()
            return "m2" in unit or "㎡" in unit or "m²" in unit

        def select_main_item(items: List[Dict]) -> Optional[Dict]:
            nonempty = [item for item in items if str(item.get("productName", "")).strip()]
            return (
                next((item for item in nonempty if str(item.get("category") or "").strip() == "门类组合"), None)
                or next((item for item in nonempty if has_complete_dimensions(item) and has_area_unit(item)), None)
                or next((item for item in nonempty if has_complete_dimensions(item)), None)
                or (nonempty[0] if nonempty else None)
            )

        with self._lock:
            quotes = self._load_unlocked()
            quotes_sorted = sorted((quote for quote in quotes if matches(quote)),
                                   key=lambda quote: quote.get("id", 0), reverse=True)
            result = []
            for q in quotes_sorted[offset:offset + limit]:
                summary = {k: v for k, v in q.items() if k not in ("items", "doorGroups")}
                groups = q.get("doorGroups") or [{"items": q.get("items") or []}]
                main_items = []
                for group in groups:
                    item = select_main_item(group.get("items", []))
                    if item:
                        main_items.append(item)
                first_item = main_items[0] if main_items else {}
                summary.update({
                    "doorSummary": first_item.get("productName", ""),
                    "doorWidth": first_item.get("width"),
                    "doorHeight": first_item.get("height"),
                    "doorCount": sum(quote_door_quantity(group) for group in groups),
                })
                result.append(summary)
            return {"quotes": result, "total": len(quotes_sorted), "limit": limit, "offset": offset}

    def get_by_id(self, quote_id: int) -> Optional[Dict]:
        """返回单个报价单（含 items）"""
        with self._lock:
            quotes = self._load_unlocked()
            for q in quotes:
                if q.get("id") == quote_id:
                    result = dict(q)
                    if not result.get("doorGroups"):
                        result["doorGroups"] = [{
                            "groupName": "第1樘门",
                            "taskId": "",
                            "pricingMode": "outerArea",
                            "trimUnitPrice": 0,
                            "items": list(result.get("items") or []),
                        }]
                    result['doorGroups'] = [dict(group, doorQuantity=quote_door_quantity(group))
                                            for group in result['doorGroups']]
                    return result
            return None

    def find_groups_by_task(self, task_id: str) -> List[Dict]:
        """Return quote groups linked to one drawing task, newest quote first."""
        task_key = str(task_id or "").strip()
        if not task_key:
            return []
        with self._lock:
            quotes = sorted(self._load_unlocked(), key=lambda item: item.get("id", 0), reverse=True)
            matches: List[Dict] = []
            for quote in quotes:
                groups = quote.get("doorGroups") or []
                for group_index, group in enumerate(groups):
                    if str(group.get("taskId") or "").strip() != task_key:
                        continue
                    matches.append({
                        "quote_id": quote.get("id"),
                        "quote_date": quote.get("quoteDate", ""),
                        "customer_name": quote.get("customerName", ""),
                        "project_name": quote.get("projectName", ""),
                        "updated_at": quote.get("updatedAt", ""),
                        "group_index": group_index,
                        "group": copy.deepcopy(group),
                    })
            return matches

    def create(self, quote_data: Dict, *, weixin_request: str = "") -> Dict:
        """创建报价单，自动验证、分配 id、设置 createdAt"""
        door_groups = self._validate_quote_data(quote_data)

        with self._lock:
            quotes = self._load_unlocked()
            if weixin_request:
                existing = next((q for q in quotes if q.get("weixinRequest") == weixin_request), None)
                if existing:
                    return dict(existing)
            max_id = max((q.get("id", 0) for q in quotes), default=0)
            now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            quote = self._build_quote(quote_data, door_groups, max_id + 1, now, now)
            if weixin_request:
                quote["weixinRequest"] = weixin_request
            quotes.append(quote)
            self._atomic_save(quotes)
            return dict(quote)

    def update(self, quote_id: int, quote_data: Dict) -> Dict:
        """覆盖更新报价单，保留原编号和创建时间。"""
        door_groups = self._validate_quote_data(quote_data)

        with self._lock:
            quotes = self._load_unlocked()
            quote_index = next(
                (index for index, quote in enumerate(quotes) if quote.get("id") == quote_id),
                None,
            )
            if quote_index is None:
                raise ValueError(f"报价单不存在: {quote_id}")

            current = quotes[quote_index]
            now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            created_at = current.get("createdAt") or now
            quote = self._build_quote(quote_data, door_groups, quote_id, created_at, now)
            if current.get("weixinRequest"):
                quote["weixinRequest"] = current["weixinRequest"]
            quotes[quote_index] = quote
            self._atomic_save(quotes)
            return dict(quote)

    def _validate_quote_data(self, quote_data: Dict) -> List[Dict]:
        if not quote_data.get("customerName", "").strip():
            raise ValueError("customerName 为必填字段")
        if not quote_data.get("quoteDate", "").strip():
            raise ValueError("quoteDate 为必填字段")

        door_groups = quote_data.get("doorGroups") or []
        items = quote_data.get("items") or []
        if not door_groups and items:
            door_groups = [{
                "groupName": "第1樘门",
                "taskId": "",
                "pricingMode": "outerArea",
                "trimUnitPrice": 0,
                "items": items,
            }]
        if not isinstance(door_groups, list) or not door_groups:
            raise ValueError("items 不能为空")
        total_items = sum(len(group.get("items") or []) for group in door_groups if isinstance(group, dict))
        if total_items == 0:
            raise ValueError("items 不能为空")
        if total_items > 100:
            raise ValueError("单张报价单最多只能有 100 个项目")

        for group_index, group in enumerate(door_groups):
            quote_door_quantity(group)
            try:
                factor = float(group.get("extraTrimFactor", 0.7))
            except (TypeError, ValueError):
                raise ValueError("另一侧门套系数须为大于等于0的有效数值")
            if not math.isfinite(factor) or factor < 0:
                raise ValueError("另一侧门套系数须为大于等于0的有效数值")
            group_items = group.get("items") or []
            if not group_items:
                raise ValueError(f"第 {group_index + 1} 樘门至少需要一个项目")
            for item_index, item in enumerate(group_items):
                if not item.get("productName", "").strip():
                    raise ValueError(f"第 {group_index + 1} 樘门第 {item_index + 1} 个项目的 productName 为必填字段")

        return door_groups

    def _build_quote(
        self,
        quote_data: Dict,
        door_groups: List[Dict],
        quote_id: int,
        created_at: str,
        updated_at: str,
    ) -> Dict:
        quote = {
            "id": quote_id,
            "customerName": quote_data["customerName"].strip(),
            "projectName": str(quote_data.get("projectName") or "").strip(),
            "quoteDate": quote_data["quoteDate"].strip(),
            "noticeText": quote_data.get("noticeText", "").strip() or "\u672c\u62a5\u4ef7\u4e0d\u542b\u7a0e\u5de5\u5382\u7ed3\u7b97\u4ef7\uff0c\u542b\u6728\u7bb1\u3002",
            "createdAt": created_at,
            "updatedAt": updated_at,
            "items": [],
            "doorGroups": [],
        }

        global_row = 0
        for group_index, group in enumerate(door_groups):
            saved_group = {
                "doorQuantity": quote_door_quantity(group),
                "groupName": str(group.get("groupName") or f"第{group_index + 1}樘门").strip(),
                "taskId": str(group.get("taskId") or "").strip(),
                "pricingMode": str(group.get("pricingMode") or "outerArea"),
                "trimUnitPrice": float(group.get("trimUnitPrice") or 0),
                "extraTrimFactor": float(group.get("extraTrimFactor", 0.7)),
                "items": [],
            }
            for item in group.get("items") or []:
                saved_item = {
                    "id": global_row + 1,
                    "accessoryId": item.get("accessoryId"),
                    "category": str(item.get("category") or ""),
                    "pricingRole": str(item.get("pricingRole") or ""),
                    "productName": item.get("productName", "").strip(),
                    "width": item.get("width"),
                    "height": item.get("height"),
                    "quantity": item.get("quantity"),
                    "openDirection": item.get("openDirection", ""),
                    "unit": item.get("unit", ""),
                    "unitPrice": item.get("unitPrice", 0),
                    "rowOrder": global_row,
                    "groupIndex": group_index,
                }
                saved_group["items"].append(saved_item)
                quote["items"].append(dict(saved_item))
                global_row += 1
            quote["doorGroups"].append(saved_group)

        return quote

    def delete(self, quote_id: int):
        """删除报价单"""
        with self._lock:
            quotes = self._load_unlocked()
            filtered = [q for q in quotes if q.get("id") != quote_id]
            if len(filtered) == len(quotes):
                raise ValueError(f"报价单不存在: {quote_id}")
            self._atomic_save(filtered)

    # ---------- 内部方法 ----------

    def _load_unlocked(self) -> List[Dict]:
        """内部读取（调用方必须持锁）"""
        try:
            with open(self.file_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, list) or any(not isinstance(quote, dict) for quote in data):
                raise ValueError("报价历史数据格式错误，请检查备份后重试")
            return data
        except FileNotFoundError:
            return []
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError("报价历史数据读取失败，请检查备份后重试") from error

    def _atomic_save(self, data: List[Dict]):
        """原子写入：先写临时文件再原子替换（需在锁内调用），写入前自动备份"""
        dirname = os.path.dirname(self.file_path) or "."
        os.makedirs(dirname, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dirname, suffix=".json")
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            backup_file_before_replace(self.file_path, self.backup_dir)
            os.replace(tmp, self.file_path)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


# ===================== AI 配置管理 =====================
class AiConfigManager:
    """管理 data/ai_config.json - AI 识别配置（简单读写，无需备份）"""

    def __init__(self, file_path: str = AI_CONFIG_FILE):
        self.file_path = file_path
        self._lock = threading.Lock()

        if not os.path.exists(self.file_path):
            default_prompt = (
                "你是一名门业报价助理，请根据上传的图纸图片提取报价需要的字段。\n"
                "请只输出 JSON，不要输出 Markdown，不要输出解释。\n"
                "JSON 结构必须如下：\n"
                "{\n"
                '  "customerName": "",\n'
                '  "projectName": "",\n'
                '  "outerWidth": null,\n'
                '  "outerHeight": null,\n'
                '  "openDirection": "",\n'
                '  "items": [\n'
                "    {\n"
                '      "productName": "",\n'
                '      "width": null,\n'
                '      "height": null,\n'
                '      "openDirection": "",\n'
                '      "unit": "",\n'
                '      "unitPrice": null\n'
                "    }\n"
                "  ],\n"
                '  "accessories": ["配件名称1", "配件名称2"],\n'
                '  "notes": ""\n'
                "}\n"
                "如果识别不到某个字段，请返回空字符串、null 或空数组。"
            )
            defaults = {
                "baseUrl": "",
                "endpointPath": "/chat/completions",
                "apiKey": "",
                "model": "",
                "prompt": default_prompt,
                "updatedAt": "",
            }
            self._save(defaults)

    # ---------- 公开 API ----------

    def get(self) -> Dict:
        """返回当前 AI 配置"""
        with self._lock:
            return self._load()

    def update(self, data: Dict, *, prepare=None) -> Dict:
        """合并更新配置，自动设置 updatedAt"""
        with self._lock:
            config = self._load()
            config.update(prepare(config, data) if prepare else data)
            config["updatedAt"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            self._save(config)
            return dict(config)

    # ---------- 内部方法 ----------

    def _load(self) -> Dict:
        """读取配置（调用方必须持锁）"""
        try:
            with open(self.file_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}

    def _save(self, data: Dict):
        """直接写入（调用方必须持锁）"""
        dirname = os.path.dirname(self.file_path) or "."
        os.makedirs(dirname, exist_ok=True)
        with open(self.file_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
