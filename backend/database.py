"""
数据库引擎层 - 从 door_26.py 原封不动提取
包含: UserDatabaseManager, TaskDatabaseManager, ImageStore
使用本地 JSON 文件进行数据持久化（后续迁移到 PostgreSQL）

v1.1 数据安全增强:
  - ImageStore: 图片文件独立存储，解除 JSON 膨胀风险
  - 自动备份: 每次写入前备份旧文件（保留最近 20 份）
  - 启动迁移: 自动将历史内联 Base64 图片迁移至文件系统
  - 数据校验: 写入前检查任务必填字段完整性
"""
import base64
import glob
import hashlib
import json
import os
import shutil
import tempfile
import threading
from datetime import datetime
from functools import wraps
from typing import Dict, List, Optional

from config import (
    USERS_DB_FILE, TASKS_DB_FILE, USERS_BACKUP_DIR, TASKS_BACKUP_DIR, IMAGES_DIR,
)

# ===================== 常量 =====================
_HASH_ITERATIONS = 100_000
_HASH_PREFIX = "pbkdf2:sha256:"
BACKUP_MAX_COUNT = 20

# 任务必填字段
_TASK_REQUIRED_FIELDS = ["id", "date", "status", "customer", "project", "door_type", "size", "params", "history"]

# 图片字段（多图数组）
_IMAGE_ARRAY_FIELDS = ["ref_images"]
# 单图字段（兼容旧数据）
_IMAGE_SINGLE_FIELDS = ["drawing_img_b64"]

# 有效的任务状态
_VALID_TASK_STATUSES = ["待绘制", "待初审", "待终审", "待修改", "已通过"]


# ===================== 密码哈希工具 =====================
def hash_password(password: str) -> str:
    """使用 PBKDF2-SHA256 对密码进行哈希"""
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _HASH_ITERATIONS)
    return _HASH_PREFIX + str(_HASH_ITERATIONS) + ":" + salt.hex() + ":" + dk.hex()


def verify_password(password: str, stored: str) -> bool:
    """验证密码是否匹配存储的哈希值"""
    if not stored.startswith(_HASH_PREFIX):
        return False
    try:
        _, hash_method, iterations_str, salt_hex, dk_hex = stored.split(":")
        salt = bytes.fromhex(salt_hex)
        dk_stored = bytes.fromhex(dk_hex)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, int(iterations_str))
        return dk == dk_stored
    except (ValueError, AttributeError):
        return False


def is_hashed(stored: str) -> bool:
    return stored.startswith(_HASH_PREFIX)


# ===================== 自动备份工具 =====================
def backup_file_before_replace(file_path: str, backup_dir: str):
    """在原子替换前备份现有文件，并清理超出保留数量的旧备份"""
    if not os.path.exists(file_path):
        return
    os.makedirs(backup_dir, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    basename = os.path.basename(file_path)
    backup_path = os.path.join(backup_dir, f"{basename}.{timestamp}.bak")
    sequence = 1
    while os.path.exists(backup_path):
        backup_path = os.path.join(backup_dir, f"{basename}.{timestamp}_{sequence:03d}.bak")
        sequence += 1
    try:
        shutil.copy2(file_path, backup_path)
    except OSError:
        return

    # 清理旧备份：保留最近 BACKUP_MAX_COUNT 份
    pattern = os.path.join(backup_dir, f"{basename}.*.bak")
    backups = sorted(glob.glob(pattern))
    while len(backups) > BACKUP_MAX_COUNT:
        oldest = backups.pop(0)
        try:
            os.unlink(oldest)
        except OSError:
            pass


# ===================== 图片文件存储 =====================
class ImageStore:
    """
    将任务中的 Base64 图片从 JSON 字段中分离，存储为独立文件。

    存储规则:
      - 单图字段: IMAGES_DIR / {task_id}_{field}.png
      - 多图字段: IMAGES_DIR / {task_id}_{field}_{index}.png
      - JSON 中仅保留文件名引用
      - 读取时透明还原为 Base64
    """

    def __init__(self, base_dir: str = IMAGES_DIR):
        self.base_dir = base_dir
        os.makedirs(base_dir, exist_ok=True)

    def _save_single(self, task_id: str, field: str, val: Optional[str]):
        """保存单张图片，返回文件名引用"""
        if val and len(val) > 200:
            try:
                image_bytes = base64.b64decode(val)
            except Exception:
                return val
            filename = f"{task_id}_{field}.png"
            filepath = os.path.join(self.base_dir, filename)
            try:
                with open(filepath, "wb") as f:
                    f.write(image_bytes)
            except OSError:
                return val
            return filename
        elif not val:
            old_file = os.path.join(self.base_dir, f"{task_id}_{field}.png")
            if os.path.exists(old_file):
                try:
                    os.unlink(old_file)
                except OSError:
                    pass
            return val
        return val

    def _save_array(self, task_id: str, field: str, images: list) -> list:
        """保存多图数组，返回文件名引用数组。清理旧文件。"""
        result = []
        for idx, img in enumerate(images):
            if img and len(img) > 200:
                try:
                    image_bytes = base64.b64decode(img)
                except Exception:
                    result.append(img)
                    continue
                filename = f"{task_id}_{field}_{idx}.png"
                filepath = os.path.join(self.base_dir, filename)
                try:
                    with open(filepath, "wb") as f:
                        f.write(image_bytes)
                except OSError:
                    result.append(img)
                    continue
                result.append(filename)
            else:
                result.append(img)
        # 清理多余的旧文件
        idx = len(result)
        while True:
            old_file = os.path.join(self.base_dir, f"{task_id}_{field}_{idx}.png")
            if os.path.exists(old_file):
                try:
                    os.unlink(old_file)
                except OSError:
                    pass
                idx += 1
            else:
                break
        return result

    def save_from_task(self, task: dict) -> dict:
        """从 task 字典中提取 Base64 图片 → 写入文件 → 替换为文件名引用"""
        task_id = task.get("id", "")
        if "ref_img_b64" in task and "ref_images" not in task:
            old_val = task.pop("ref_img_b64")
            task["ref_images"] = [old_val] if old_val else []
        # 多图字段
        for field in _IMAGE_ARRAY_FIELDS:
            val = task.get(field)
            if isinstance(val, list):
                task[field] = self._save_array(task_id, field, val)
            elif val is None:
                task[field] = []
        # 单图字段
        for field in _IMAGE_SINGLE_FIELDS:
            if field in task:
                val = task.get(field)
                task[field] = self._save_single(task_id, field, str(val) if val is not None else None)
        return task

    def _load_single(self, task_id: str, field: str, val: str) -> Optional[str]:
        """加载单张图片，从文件还原为 Base64"""
        if val and len(val) < 200:
            filepath = os.path.join(self.base_dir, val)
            if os.path.exists(filepath):
                try:
                    with open(filepath, "rb") as f:
                        return base64.b64encode(f.read()).decode("utf-8")
                except OSError:
                    return None
            return None
        return val or None

    def _load_array(self, task_id: str, field: str, images: list) -> list:
        """加载多图数组，从文件还原为 Base64"""
        result = []
        for img in images:
            if isinstance(img, str) and len(img) < 200:
                filepath = os.path.join(self.base_dir, img)
                if os.path.exists(filepath):
                    try:
                        with open(filepath, "rb") as f:
                            result.append(base64.b64encode(f.read()).decode("utf-8"))
                    except OSError:
                        pass
            elif isinstance(img, str) and len(img) > 200:
                result.append(img)
        return result

    def load_to_task(self, task: dict) -> dict:
        """读取 task 时，将文件名引用还原为完整的 Base64"""
        task_id = task.get("id", "")
        if "ref_img_b64" in task and "ref_images" not in task:
            old_val = task.pop("ref_img_b64")
            task["ref_images"] = [old_val] if old_val else []
        # 多图字段
        for field in _IMAGE_ARRAY_FIELDS:
            val = task.get(field)
            if isinstance(val, list):
                task[field] = self._load_array(task_id, field, val)
            elif not val:
                task[field] = []
        # 单图字段
        for field in _IMAGE_SINGLE_FIELDS:
            val = task.get(field)
            task[field] = self._load_single(task_id, field, val) if val else None
        return task

    def delete_task_images(self, task_id: str):
        """删除某个任务的所有关联图片文件"""
        # 单图字段
        for field in _IMAGE_SINGLE_FIELDS:
            filepath = os.path.join(self.base_dir, f"{task_id}_{field}.png")
            if os.path.exists(filepath):
                try:
                    os.unlink(filepath)
                except OSError:
                    pass
        # 多图字段
        for field in _IMAGE_ARRAY_FIELDS:
            idx = 0
            while True:
                filepath = os.path.join(self.base_dir, f"{task_id}_{field}_{idx}.png")
                if os.path.exists(filepath):
                    try:
                        os.unlink(filepath)
                    except OSError:
                        pass
                    idx += 1
                else:
                    break
        # 兼容旧 ref_img_b64
        old_file = os.path.join(self.base_dir, f"{task_id}_ref_img_b64.png")
        if os.path.exists(old_file):
            try:
                os.unlink(old_file)
            except OSError:
                pass

    def migrate_existing_tasks(self, tasks: list) -> tuple:
        """
        启动迁移：扫描已有任务，将内联 Base64 图片迁移到文件系统。
        同时将旧 ref_img_b64 字段迁移到 ref_images 数组。
        """
        modified = False
        for task in tasks:
            if "id" not in task:
                continue
            task_id = task["id"]
            # 迁移旧的 ref_img_b64 → ref_images
            if "ref_img_b64" in task and "ref_images" not in task:
                modified = True
                val = task.pop("ref_img_b64")
                if val and len(str(val)) > 200:
                    filename = f"{task_id}_ref_images_0.png"
                    filepath = os.path.join(self.base_dir, filename)
                    if not os.path.exists(filepath):
                        try:
                            with open(filepath, "wb") as f:
                                f.write(base64.b64decode(val))
                        except Exception:
                            pass
                    task["ref_images"] = [filename]
                elif val and len(str(val)) < 200:
                    task["ref_images"] = [val]
                else:
                    task["ref_images"] = []
            # 迁移 drawing_img_b64
            field = "drawing_img_b64"
            val = task.get(field)
            if val and len(str(val)) > 200:
                filename = f"{task_id}_{field}.png"
                filepath = os.path.join(self.base_dir, filename)
                if not os.path.exists(filepath):
                    try:
                        with open(filepath, "wb") as f:
                            f.write(base64.b64decode(val))
                    except Exception:
                        continue
                task[field] = filename
                modified = True
        return tasks, modified


# ===================== 用户权限管理 =====================
def _user_write_locked(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._permission_lock:
            return method(self, *args, **kwargs)
    return locked


class UserDatabaseManager:
    _file_locks = {}
    _file_locks_guard = threading.Lock()

    def __init__(self, file_path: str = USERS_DB_FILE, backup_dir: str = USERS_BACKUP_DIR):
        self.file_path = file_path
        self.backup_dir = backup_dir
        with self._file_locks_guard:
            key = os.path.normcase(os.path.realpath(file_path))
            self._permission_lock = self._file_locks.setdefault(key, threading.RLock())
        os.makedirs(backup_dir, exist_ok=True)
        if not os.path.exists(self.file_path):
            default_users = {
                "admin": {"password": hash_password("admin888"), "role": "超级管理员", "name": "系统管理员", "default_module": "后台管理"},
                "A": {"password": hash_password("123654"), "role": "录入员", "name": "销售小A", "default_module": "图纸信息录入"},
                "B": {"password": hash_password("123"), "role": "录入员", "name": "技术小B", "default_module": "图纸信息录入"},
                "C": {"password": hash_password("123"), "role": "录入员", "name": "初审小C", "default_module": "图纸信息录入"},
                "D": {"password": hash_password("123"), "role": "总工", "name": "总工小D", "default_module": "图纸终审"}
            }
            self._atomic_save(default_users)
        else:
            # 每次启动：确保 admin 存在 + 迁移明文密码
            self._startup_ensure_and_migrate()

    def load_all_users(self) -> Dict:
        try:
            with open(self.file_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except FileNotFoundError:
            print(f"[UserDB] 用户数据库文件不存在: {self.file_path}，将返回空字典")
            return {}
        except json.JSONDecodeError as e:
            print(f"[UserDB] 用户数据库 JSON 格式错误: {e}")
            return {}
        except PermissionError as e:
            print(f"[UserDB] 无权限读取用户数据库: {e}")
            return {}
        except Exception as e:
            print(f"[UserDB] 读取用户数据库失败 ({type(e).__name__}): {e}")
            return {}

    def save(self, users: Dict):
        self._atomic_save(users)

    def _atomic_save(self, users: Dict):
        """原子写入：先写临时文件再原子替换，防止并发读写导致数据损坏"""
        dirname = os.path.dirname(self.file_path) or "."
        os.makedirs(dirname, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dirname, suffix=".json")
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(users, f, ensure_ascii=False, indent=2)
            backup_file_before_replace(self.file_path, self.backup_dir)
            os.replace(tmp, self.file_path)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    @_user_write_locked
    def _startup_ensure_and_migrate(self):
        """启动时：确保 admin 存在 + 迁移所有明文密码 + 环境变量密码覆盖"""
        try:
            users = self.load_all_users()
            changed = False

            # 1. 仅在 admin 不存在时创建默认 admin
            if "admin" not in users:
                users["admin"] = {
                    "password": hash_password("admin888"),
                    "role": "超级管理员",
                    "name": "系统管理员",
                    "default_module": "后台管理"
                }
                changed = True

            # 2. 环境变量 ADMIN_PASSWORD 覆盖：云端部署时强制同步 admin 密码
            env_pwd = os.environ.get("ADMIN_PASSWORD", "").strip()
            if env_pwd and "admin" in users:
                stored = users["admin"].get("password", "")
                if not is_hashed(stored) or not verify_password(env_pwd, stored):
                    users["admin"]["password"] = hash_password(env_pwd)
                    changed = True

            # 3. 迁移所有明文密码
            for uid, info in users.items():
                pwd = info.get("password", "")
                if pwd and not is_hashed(pwd):
                    info["password"] = hash_password(pwd)
                    changed = True

            # 4. 一次性迁移销售小A的旧默认密码，后续人工修改不会被启动过程覆盖。
            sales_a = users.get("A")
            if sales_a:
                stored = sales_a.get("password", "")
                if stored and any(verify_password(candidate, stored) for candidate in ("123", "123456")):
                    sales_a["password"] = hash_password("123654")
                    changed = True

            # 只转换旧版内置岗位。后台手工保存的账号总有 permissions 字段，不能在重启时改回。
            for uid, name, role, module in (
                ("B", "技术小B", "绘图员", "图纸绘制"),
                ("C", "初审小C", "初审员", "图纸初审"),
            ):
                user = users.get(uid)
                if not user or "permissions" in user:
                    continue
                if (user.get("name"), user.get("role"), user.get("default_module")) == (name, role, module):
                    user.update(role="录入员", default_module="图纸信息录入")
                    changed = True

            if changed:
                self._atomic_save(users)
        except Exception as e:
            print(f"[UserDB] 启动迁移/初始化失败 ({type(e).__name__}): {e}")

    @_user_write_locked
    def authenticate(self, uid: str, pwd: str) -> Optional[Dict]:
        """验证用户登录。支持哈希密码，并自动升级遗留的明文记录"""
        users = self.load_all_users()
        if uid not in users:
            return None
        stored = users[uid].get("password", "")

        if is_hashed(stored):
            if not verify_password(pwd, stored):
                return None
        else:
            # 遗留明文密码 — 直接比对后升级为哈希
            if stored != pwd:
                return None
            users[uid]["password"] = hash_password(pwd)
            self._atomic_save(users)

        user_info = users[uid].copy()
        user_info["uid"] = uid
        return user_info

    @_user_write_locked
    def add_or_update_user(self, uid: str, pwd: str, role: str, name: str, permissions: Optional[List[str]] = None):
        if uid == "admin":
            raise ValueError("内置 admin 账号不能通过普通创建接口覆盖")
        users = self.load_all_users()
        module_map = {
            "超级管理员": "后台管理",
            "录入员": "图纸信息录入",
            "绘图员": "图纸绘制",
            "初审员": "图纸初审",
            "总工": "图纸终审"
        }
        users[uid] = {
            **users.get(uid, {}),
            "password": hash_password(pwd),
            "role": role,
            "name": name,
            "default_module": module_map.get(role, "图纸信息录入"),
            "permissions": sorted(set(permissions or [])),
        }
        self.save(users)

    def update_management_permissions(self, uid: str, permissions: List[str], operator: Dict, reason: str):
        from business_permissions import ALL_BUSINESS_PERMISSIONS, business_permissions, is_business_admin
        unknown = set(permissions) - ALL_BUSINESS_PERMISSIONS
        if unknown:
            raise ValueError("未知权限：" + ", ".join(sorted(unknown)))
        if not reason.strip():
            raise ValueError("请填写授权调整原因")
        with self._permission_lock:
            users = self.load_all_users()
            if uid not in users:
                raise LookupError("账号不存在")
            target = {**users[uid], "uid": uid}
            if is_business_admin(target):
                raise ValueError("超级管理员和销售小A固定保留经营管理全权限")
            before = sorted(business_permissions(target))
            users[uid]["management_permissions"] = sorted(set(permissions))
            after = sorted(business_permissions({**users[uid], "uid": uid}))
            users[uid].setdefault("permission_audit", []).append({
                "operator_uid": str(operator.get("uid") or ""), "before": before, "after": after,
                "reason": reason.strip(), "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            })
            self._atomic_save(users)
            return users[uid]

    @_user_write_locked
    def reset_password(self, uid: str, password: str):
        users = self.load_all_users()
        if uid not in users:
            raise LookupError('用户不存在')
        users[uid]['password'] = hash_password(password)
        self._atomic_save(users)

    @_user_write_locked
    def delete_user(self, uid: str):
        users = self.load_all_users()
        if uid in users and uid != "admin":
            del users[uid]
            self.save(users)


# ===================== 任务流转管理 =====================
class TaskDatabaseManager:
    def __init__(
        self,
        file_path: str = TASKS_DB_FILE,
        backup_dir: str = TASKS_BACKUP_DIR,
        image_store: Optional[ImageStore] = None,
    ):
        self.file_path = file_path
        self.backup_dir = backup_dir
        self.image_store = image_store or ImageStore()
        self._lock = threading.Lock()
        os.makedirs(backup_dir, exist_ok=True)

        if not os.path.exists(self.file_path):
            self._atomic_save([])
        else:
            self._migrate_images_on_startup()

    def _migrate_images_on_startup(self):
        """启动时：扫描已有任务，将内联 Base64 图片迁移到文件系统"""
        try:
            with self._lock:
                tasks = self._load_unlocked()
                migrated, modified = self.image_store.migrate_existing_tasks(tasks)
                if modified:
                    self._atomic_save(migrated)
                    print(f"[ImageStore] 启动迁移完成：已迁移 {modified} 条任务的内联图片")
        except Exception:
            pass

    def load_all_tasks(self) -> List[Dict]:
        """线程安全读取：持锁防止读到写中间态"""
        with self._lock:
            try:
                with open(self.file_path, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception:
                return []

    def save(self, tasks: List[Dict]):
        self._atomic_save(tasks)

    def _validate_task(self, task: dict, is_update: bool = False):
        """校验任务数据完整性"""
        if not is_update:
            for field in _TASK_REQUIRED_FIELDS:
                if field not in task:
                    raise ValueError(f"任务缺少必填字段: {field}")
        if "status" in task and task["status"] not in _VALID_TASK_STATUSES:
            raise ValueError(f"无效的任务状态: {task['status']}，合法值: {_VALID_TASK_STATUSES}")

    def _atomic_save(self, tasks: List[Dict]):
        """原子写入：先写临时文件再原子替换（需在锁内调用），写入前自动备份"""
        dirname = os.path.dirname(self.file_path) or "."
        os.makedirs(dirname, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dirname, suffix=".json")
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(tasks, f, ensure_ascii=False, indent=2)
            backup_file_before_replace(self.file_path, self.backup_dir)
            os.replace(tmp, self.file_path)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def add_task(self, new_task: Dict):
        """原子操作：验证 → 提取图片 → 持锁写入"""
        self._validate_task(new_task)
        with self._lock:
            tasks = self._load_unlocked()
            new_task = dict(new_task)
            new_task = self.image_store.save_from_task(new_task)
            tasks.insert(0, new_task)
            self._atomic_save(tasks)

    @staticmethod
    def _same_weixin_form(task, form, explicit_date):
        # The web form defaults an omitted delivery date to today on every review.
        old = task["params"]
        if not explicit_date:
            form = {**form, "dhrq": old.get("dhrq")}
        return old == form

    def matches_weixin_task(self, task_id, source, form, explicit_date):
        with self._lock:
            with open(self.file_path, encoding="utf-8") as f:
                task = next((t for t in json.load(f) if t["id"] == task_id), None)
            return bool(task and task.get("weixin_source") == source and not task.get("weixin_locked")
                        and task["status"] == "待绘制" and task.get("confirm_status") == "未确认"
                        and self._same_weixin_form(task, form, explicit_date))

    def save_weixin_task(self, new_task: Dict, source: str, expected_id: str, history=None, *, explicit_date=True):
        """Link one private draft to one task, including retries after a SQLite rollback."""
        self._validate_task(new_task)
        with self._lock:
            # A failed read must never look like an empty drawing database.
            with open(self.file_path, encoding="utf-8") as f:
                tasks = json.load(f)
            existing = next((t for t in tasks if t.get("weixin_source") == source), None)
            if expected_id and (not existing or existing["id"] != expected_id):
                return expected_id, "原任务不存在，未重新建单。"
            if not existing:
                if any(t["id"] == new_task["id"] for t in tasks):
                    raise ValueError("任务编号冲突，请重试")
                task = dict(new_task, from_weixin=True, weixin_source=source, weixin_locked=history is None)
                tasks.insert(0, self.image_store.save_from_task(task))
                self._atomic_save(tasks)
                return task["id"], ""
            task_id = existing["id"]
            if history is None:
                return task_id, "这份草稿已有任务，请打开原任务核对。"
            if (not existing.get("weixin_locked") and existing["status"] == "待绘制"
                    and existing.get("confirm_status") == "未确认"
                    and self._same_weixin_form(existing, new_task["params"], explicit_date)):
                return task_id, ""
            if (existing.get("weixin_locked") or existing["status"] != "待绘制"
                    or existing.get("quote_status") != "未报价" or existing.get("confirm_status") != "未确认"):
                return task_id, "ERP 已处理，微信修改未覆盖原任务，请在网页核对。"
            changes = history(existing["params"], new_task["params"])
            if changes["changes"]:
                for key in ("params", "customer", "door_type", "size", "project", "date"):
                    existing[key] = new_task[key]
                existing.setdefault("history", []).append(changes)
                self._atomic_save(tasks)
            return task_id, ""

    def quote_weixin_task(self, task_id, source, save, *, read_only_match=None):
        """Keep a linked drawing stable while saving the confirmed price."""
        with self._lock:
            with open(self.file_path, encoding="utf-8") as f:
                tasks = json.load(f)
            task = next((t for t in tasks if t["id"] == task_id), None)
            if read_only_match:
                if not task or not read_only_match(task):
                    raise ValueError("原图纸已修改或删除")
                return save()
            if not task or task.get("weixin_source") != source or task.get("weixin_locked"):
                raise ValueError("原图纸已修改或删除")
            saved = save()
            if task.get("quote_status") != "已报价":
                task["quote_status"] = "已报价"
                self._atomic_save(tasks)
            return saved

    def update_task(self, task_id: str, updated_data: Dict):
        """原子操作：持锁完成读-改-写，并处理图片字段"""
        with self._lock:
            tasks = self._load_unlocked()
            found = False
            for i, task in enumerate(tasks):
                if task["id"] == task_id:
                    if task.get("from_weixin") and any(task.get(k) != v for k, v in updated_data.items()):
                        task["weixin_locked"] = True
                    tasks[i].update(updated_data)
                    # 将该任务的图片字段提取到文件
                    tasks[i] = self.image_store.save_from_task(tasks[i])
                    found = True
                    break
            if not found:
                raise ValueError(f"任务不存在: {task_id}")
            self._atomic_save(tasks)

    def get_task(self, task_id: str) -> Optional[Dict]:
        """只读操作：持锁确保读到一致数据，透明还原图片 Base64"""
        with self._lock:
            tasks = self._load_unlocked()
            for task in tasks:
                if task["id"] == task_id:
                    task_copy = dict(task)
                    return self.image_store.load_to_task(task_copy)
            return None

    def delete_task(self, task_id: str):
        """原子操作：持锁完成读-改-写，同时清理关联图片文件"""
        with self._lock:
            tasks = self._load_unlocked()
            filtered_tasks = []
            deleted = False
            for t in tasks:
                if t["id"] == task_id:
                    deleted = True
                else:
                    filtered_tasks.append(t)
            if not deleted:
                raise ValueError(f"任务不存在: {task_id}")
            self._atomic_save(filtered_tasks)
            # 锁外删除图片（不影响数据一致性）
            self.image_store.delete_task_images(task_id)

    def _load_unlocked(self) -> List[Dict]:
        """内部读取（调用方必须持锁）"""
        try:
            with open(self.file_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return []
