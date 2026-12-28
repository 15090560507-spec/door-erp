"""
西州将军铜门 - 生产图纸协同系统 FastAPI 后端
从 door_26.py (Streamlit 单体应用) 提取核心逻辑重构为前后端分离架构
"""
import copy
import json
import os
import uuid
import datetime
import hashlib
import logging
import math
import sqlite3
import threading
import time
from collections import Counter, OrderedDict
from zoneinfo import ZoneInfo
from typing import List, Optional, Dict
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Depends
from fastapi.responses import Response
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

from config import DATA_DIR, JWT_SECRET, LEGACY_PRODUCTION_ENABLED, TEMPLATE_PATH
from database import UserDatabaseManager, TaskDatabaseManager, hash_password
from auth import (
    ENTRY_ROLES,
    TASK_ROLES,
    create_token,
    get_current_user,
    public_user_info,
    public_users_map,
    require_permissions,
    require_roles,
    require_super_admin,
    verify_token,
)
from cad_options import TRIM_BLOCKS, normalize_cad_options, normalize_trim
from models import (
    CADRequest,
    LoginRequest, LoginResponse,
    UserCreateRequest, ResetPasswordRequest,
    TaskCreateRequest, TaskUpdateRequest, TaskResponse, TaskListResponse,
)
from drawing import run_integrated_system
from drawing import _load_template
from cad_order_layout import ORDER_LAYOUT_VERSION
from cad_download import CAD_DOWNLOAD_VERSION, editable_sheet_dxf
from cad_sheet_branding import normalize_order_title
from cad_preview import render_dxf_svg
from utils import parse_dim_str, parse_gap_str
from quote_routes import quote_router, quote_db
from reference_pattern_routes import router as reference_pattern_router
from door_intake import router as door_intake_router
import weixin_intake
import weixin_tasks
from render_routes import render_router
from fulfillment_routes import (
    configure_sales_order_repository as configure_fulfillment_sales_orders,
    configure_task_repository as configure_fulfillment_tasks,
    configure_user_repository as configure_fulfillment_users,
    fulfillment_db,
    router as fulfillment_router,
)
from inventory_routes import configure_inventory_database, router as inventory_router
from sales_order_routes import (
    configure_fulfillment_provisioner,
    configure_task_repository as configure_sales_order_tasks,
    router as sales_order_router,
    sales_order_db,
)
from sales_order_fulfillment_service import SalesOrderFulfillmentService
from production_models import ProductionReleaseRequest
from production_routes import (
    configure_task_repository,
    production_source_revision,
    router as production_router,
    production_db,
)
from rendering.cad_line_art import export_dxf_line_art
from rendering.cad_sheet_jpg import PLOT_CONFIG_VERSION, render_dxf_sheet_jpg
from rendering.legacy_cleanup import cleanup_legacy_layered_outputs
from trim_geometry import calculate_quote_trim_metrics
from erpnext_bridge import sync_order_to_erpnext
from door_cad.router import router as door_cad_router
from bom_routes import router as bom_router
from operations_routes import router as operations_router
from business_access_routes import router as business_access_router
from production_confirmation import router as production_confirmation_router, configure_task_repository as configure_confirmation_tasks

# ===================== FastAPI 应用初始化 =====================
app = FastAPI(
    title="西州将军铜门 - 生产图纸协同系统 API",
    version="1.0.0",
    description="铜门生产图纸协同系统后端服务，提供 CAD 图纸生成和任务流转管理",
)

_cors_origins_str = os.environ.get("CORS_ORIGINS", "http://localhost:3000,http://124.223.87.161:3000")
_cors_origins = [o.strip() for o in _cors_origins_str.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
)

app.include_router(quote_router)
app.include_router(reference_pattern_router)
app.include_router(door_intake_router)
app.include_router(weixin_intake.router)
app.include_router(render_router)
if LEGACY_PRODUCTION_ENABLED:
    app.include_router(production_router)
app.include_router(fulfillment_router)
app.include_router(inventory_router)
app.include_router(sales_order_router)
app.include_router(door_cad_router)
app.include_router(bom_router)
app.include_router(operations_router)
app.include_router(business_access_router)
app.include_router(production_confirmation_router)
cleanup_legacy_layered_outputs()

# ===================== 数据库实例 =====================
user_db = UserDatabaseManager()
task_db = TaskDatabaseManager()
configure_confirmation_tasks(task_db)
configure_task_repository(task_db)
configure_fulfillment_tasks(task_db)
configure_fulfillment_users(user_db)
configure_sales_order_tasks(task_db)
configure_fulfillment_sales_orders(sales_order_db)
configure_fulfillment_provisioner(SalesOrderFulfillmentService(sales_order_db, fulfillment_db))
configure_inventory_database(fulfillment_db.inventory_db)


SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
logger = logging.getLogger(__name__)
CAD_CACHE_TTL_SECONDS = 15 * 60
CAD_CACHE_MAX_ITEMS = 12
_cad_cache: "OrderedDict[str, dict]" = OrderedDict()
_cad_cache_lock = threading.Lock()
_sheet_plot_lock = threading.Lock()


def shanghai_now() -> datetime.datetime:
    return datetime.datetime.now(SHANGHAI_TZ)


def normalize_task_date(value: Optional[str]) -> str:
    """Normalize task dates so filters accept YYYY-MM-DD, YYYY/MM/DD, and YYYY.MM.DD."""
    if not value:
        return ""
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            return datetime.datetime.strptime(text, fmt).strftime("%Y.%m.%d")
        except ValueError:
            continue
    return text.replace("-", ".").replace("/", ".")


SIMPLE_PRODUCT_NAMES = {"牌匾", "铝艺栅栏", "雨棚", "其他"}
LENGTH_PRODUCT_NAMES = {"牌匾", "雨棚", "其他"}
LEFT_RIGHT_OPENINGS = {"左开", "右开", "左右开"}
INNER_OUTER_OPENINGS = {"内开", "外开", "内外开"}


def _opening_selected(value: object, option: str) -> bool:
    text = str(value or "").strip()
    if text == "左右开" and option in {"左开", "右开"}:
        return True
    if text == "内外开" and option in {"内开", "外开"}:
        return True
    return option in text


def _validate_task_params(params: Dict) -> None:
    """Apply the same required-field rules to task writes and direct CAD calls."""
    product_name = str(params.get("product_name") or "").strip()
    if not product_name:
        raise HTTPException(status_code=400, detail="产品名称为必填项")
    if not str(params.get("ys") or "").strip():
        raise HTTPException(status_code=400, detail="颜色为必填项")
    if product_name in SIMPLE_PRODUCT_NAMES:
        return

    outer_modes = ("has_outer", "has_outer_portal", "has_outer_portal2", "has_outer_landscape")
    if sum(bool(params.get(key)) for key in outer_modes) > 1:
        raise HTTPException(status_code=400, detail="外包套、外门头门柱、外门头门柱2、一门一景只能选一项")
    for side, label, width in (("outer", "外", "trim_front_in"), ("inner", "内", "trim_back_in")):
        if not params.get("has_" + side, side == "outer"):
            continue
        style = normalize_trim(params.get("trim_style_" + side))
        if style and style not in TRIM_BLOCKS:
            raise HTTPException(status_code=400, detail=f"{label}包套款式「{style}」没有对应图块，请重新选择")
        if width in params:
            try:
                valid_width = float(params[width]) > 0
            except (TypeError, ValueError):
                valid_width = False
            if not valid_width:
                raise HTTPException(status_code=400, detail=f"{label}包套宽度必须大于零")

    try:
        thickness = float(params.get("mshd"))
    except (TypeError, ValueError):
        thickness = 0
    if thickness <= 0:
        raise HTTPException(status_code=400, detail="门扇厚度为必填项")

    left_right = str(params.get("sel_kx") or "").strip()
    inner_outer = str(params.get("sel_nk") or "").strip()
    if left_right not in LEFT_RIGHT_OPENINGS:
        raise HTTPException(status_code=400, detail="左右开向至少选择一项")
    if inner_outer not in INNER_OUTER_OPENINGS:
        raise HTTPException(status_code=400, detail="内外开向至少选择一项")
    if not str(params.get("st_val") or "").strip():
        raise HTTPException(status_code=400, detail="锁体类型为必填项")


def _numeric(value: object, fallback: float = 0) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) else fallback
    except (TypeError, ValueError):
        return fallback


def _frame_sections(params: Dict):
    product = str(params.get("product_name") or "").strip()
    left, right, top = (params.get(key) for key in ("fw_left_str", "fw_right_str", "fw_top_str"))
    if product in {"平移门", "地弹簧门", "天弹簧门"}:
        left = right = "55/55"
        top = "235/235" if product == "平移门" else "55/55"
        bottom = "0"
    else:
        if params.get("door_type") in {"对开门", "子母门", "两定两开", "四开门", "折叠四开门"} and (left, right) == ("55/85", "55/62"):
            left = "55/62"
        bottom = params.get("th_str")
        if params.get("threshold_type") == "吊脚" or params.get("has_dj"):
            bottom = "0"
        elif params.get("threshold_type") == "平底槛":
            bottom = str(max(0, _numeric(params.get("pdk"))))
    return [sorted(parse_dim_str(str(value), 60, 60)) for value in (left, right, top, bottom)]


def _resolve_frame_dimensions(params: Dict) -> tuple[float, float]:
    stored_width = _numeric(params.get("dw"))
    stored_height = _numeric(params.get("dh"))
    if not params.get("use_light_size"):
        return stored_width, stored_height

    light_width = _numeric(params.get("light_w"))
    light_height = _numeric(params.get("light_h"))
    if light_width <= 0 or light_height <= 0:
        return stored_width, stored_height

    # 开向只改变见光所在的视图，见光始终扣大边。
    left, right, top, bottom = (section[1] for section in _frame_sections(params))
    return max(300, light_width + left + right), max(600, light_height + top + bottom)


def _task_summary_from_params(params: Dict) -> Dict:
    """从表单参数推导汇总表字段（时间/客户/项目/门型/尺寸）。

    表单参数修改后必须重新推导，保证汇总表与表单内容始终一致。
    """
    product_name = str(params.get("product_name", "") or "")
    is_simple_product = product_name in SIMPLE_PRODUCT_NAMES
    dimension_name = "宽×长" if product_name in LENGTH_PRODUCT_NAMES else "宽×高"
    frame_width, frame_height = _resolve_frame_dimensions(params)
    has_transom = str(params.get("sel_qc") or "").strip() in {"玻璃", "封闭"}
    if has_transom:
        frame_height += max(0, _numeric(params.get("qc_height")))
    size = f"{frame_width:g} x {frame_height:g} (门框)"
    if is_simple_product:
        size = f"{params.get('dw', 0)} x {params.get('dh', 0)} ({dimension_name})"
    return {
        "date": normalize_task_date(params.get("dhrq", "")) or shanghai_now().strftime("%Y.%m.%d"),
        "customer": str(params.get("dhdw", "") or ""),
        "project": str(params.get("gdmc", "") or ""),
        "door_type": product_name if is_simple_product else str(params.get("door_type", "") or ""),
        "size": size,
    }


def _task_matches_query(task: Dict, query: str) -> bool:
    """搜索检索：客户/项目/订单号/编号/时间 中包含关键词即命中。"""
    text = query.strip().lower()
    if not text:
        return True
    params = task.get("params") or {}
    haystack = " ".join(str(value) for value in (
        task.get("customer"), task.get("project"), task.get("date"), task.get("id"), task.get("door_type"),
        task.get("weixin_account"),
        params.get("dhdw"), params.get("gdmc"), params.get("ddh"), params.get("order_title"),
    ) if value)
    return text in haystack.lower()


def _cad_cache_key(req: CADRequest) -> str:
    try:
        template_version = os.stat(TEMPLATE_PATH).st_mtime_ns
    except OSError:
        template_version = 0
    payload = {
        "template": template_version,
        "layout": ORDER_LAYOUT_VERSION,
        "request": req.model_dump(mode="json"),
    }
    payload["request"].pop("reference_pattern_jobs", None)
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _cached_cad(req: CADRequest) -> tuple[str, bytes, bool]:
    _validate_task_params(req.model_dump())
    key = _cad_cache_key(req)
    now = time.monotonic()
    with _cad_cache_lock:
        entry = _cad_cache.get(key)
        if entry and now - entry["created"] <= CAD_CACHE_TTL_SECONDS:
            _cad_cache.move_to_end(key)
            logger.info("[cad] cache_hit key=%s bytes=%d", key[:10], len(entry["dxf"]))
            return key, entry["dxf"], True
        if entry:
            _cad_cache.pop(key, None)

    started = time.perf_counter()
    info_map, check_map, draw_params = build_cad_params(req)
    params_elapsed = time.perf_counter() - started
    result_msg, buffer = run_integrated_system(info_map, check_map, draw_params, lambda _msg: None)
    if buffer is None:
        raise HTTPException(status_code=500, detail=result_msg)
    dxf_bytes = buffer.getvalue().encode("utf-8")
    total_elapsed = time.perf_counter() - started

    with _cad_cache_lock:
        _cad_cache[key] = {
            "created": now,
            "dxf": dxf_bytes,
            "svg": None,
            "sheet_jpg": None,
            "layout_warning": result_msg.split("Adaptive layout skipped:", 1)[-1].strip()
            if "Adaptive layout skipped:" in result_msg else "",
        }
        _cad_cache.move_to_end(key)
        while len(_cad_cache) > CAD_CACHE_MAX_ITEMS:
            _cad_cache.popitem(last=False)

    logger.info(
        "[cad] generated key=%s params=%.3fs engine=%.3fs total=%.3fs bytes=%d",
        key[:10],
        params_elapsed,
        total_elapsed - params_elapsed,
        total_elapsed,
        len(dxf_bytes),
    )
    return key, dxf_bytes, False


def _cad_layout_headers(key: str) -> Dict[str, str]:
    with _cad_cache_lock:
        warning = (_cad_cache.get(key) or {}).get("layout_warning", "")
    return {"X-CAD-Layout-Warning": quote(warning)} if warning else {}


def _cached_cad_download(key: str, dxf_bytes: bytes) -> tuple[bytes, bool]:
    cache_field = f"download:{CAD_DOWNLOAD_VERSION}"
    with _cad_cache_lock:
        entry = _cad_cache.get(key)
        if entry and entry.get(cache_field):
            return entry[cache_field], True
    started = time.perf_counter()
    result = editable_sheet_dxf(dxf_bytes)
    with _cad_cache_lock:
        entry = _cad_cache.get(key)
        if entry and entry.get("dxf") == dxf_bytes:
            entry[cache_field] = result
    logger.info("[cad] editable_download key=%s elapsed=%.3fs bytes=%d",
                key[:10], time.perf_counter() - started, len(result))
    return result, False


def _cached_cad_svg(key: str, dxf_bytes: bytes, doors_only: bool = False) -> tuple[str, bool]:
    cache_field = "svg:door-views-v2" if doors_only else "svg"
    with _cad_cache_lock:
        entry = _cad_cache.get(key)
        if entry and entry.get(cache_field):
            return entry[cache_field], True
    started = time.perf_counter()
    svg = render_dxf_svg(dxf_bytes.decode("utf-8"), doors_only=doors_only)
    with _cad_cache_lock:
        entry = _cad_cache.get(key)
        if entry:
            entry[cache_field] = svg
    logger.info("[cad] preview_rendered key=%s elapsed=%.3fs", key[:10], time.perf_counter() - started)
    return svg, False


def _cached_cad_sheet_jpg(key: str, dxf_bytes: bytes) -> tuple[dict, bool]:
    cache_field = f"sheet_jpg:{PLOT_CONFIG_VERSION}"
    with _cad_cache_lock:
        entry = _cad_cache.get(key)
        if entry and entry.get(cache_field):
            return entry[cache_field], True
    started = time.perf_counter()
    # A full-size plot uses a large pixel buffer and process-wide pyplot state.
    with _sheet_plot_lock:
        result = render_dxf_sheet_jpg(dxf_bytes.decode("utf-8"))
    with _cad_cache_lock:
        entry = _cad_cache.get(key)
        if entry:
            entry[cache_field] = result
    logger.info(
        "[cad] sheet_jpg_rendered key=%s elapsed=%.3fs size=%dx%d order_form=%s",
        key[:10],
        time.perf_counter() - started,
        result["width"],
        result["height"],
        result["usedOrderForm"],
    )
    return result, False


def _raise_cad_error(stage: str, exc: Exception) -> None:
    """保留业务校验错误，并为未知 CAD 异常返回可定位的阶段信息。"""
    if isinstance(exc, HTTPException):
        raise exc
    detail = str(exc).strip() or exc.__class__.__name__
    logger.exception("[cad] %s failed", stage)
    status_code = 400 if isinstance(exc, ValueError) else 500
    raise HTTPException(status_code=status_code, detail=f"{stage}失败：{detail}") from exc

# 确保 data 目录存在
os.makedirs(DATA_DIR, exist_ok=True)


# ===================== 启动事件：预加载模板 =====================
@app.on_event("startup")
async def startup_preload_template():
    """应用启动时预加载 DXF 模板到内存缓存"""
    _load_template()
    print(f"[startup] DXF 模板已加载到内存缓存")


# ===================== 辅助函数：表单参数组装 =====================
def _resolve_mid_door_width(req: CADRequest, door_type: str) -> float:
    """Convert the user-facing middle clear width to the legacy leaf width."""
    clear_width = float(req.mid_clear_width or 0)
    if door_type not in {"两定两开", "四开门"} or clear_width <= 0:
        return float(req.mid_door_width)

    middle_gap = max(float(req.middle_gap or 0), 0)
    if req.has_pillar:
        pillar_parts = parse_dim_str(req.pillar_width_str, 55, 85)
        pillar_small = min(pillar_parts[0], pillar_parts[1])
        pillar_big = max(pillar_parts[0], pillar_parts[1])
        front_pillar_width = pillar_big if _opening_selected(req.sel_nk, "内开") else pillar_small
        leaf_width = (clear_width - pillar_small - 3 * middle_gap + front_pillar_width) / 2
    else:
        leaf_width = (clear_width - middle_gap) / 2

    if leaf_width <= 0:
        raise ValueError("中门内空宽过小，请检查中缝和立柱尺寸")
    return leaf_width


def build_cad_params(req: CADRequest):
    """
    将 CADRequest 组装为 info_map, check_map, draw_params
    原封不动地从 door_26.py 的 generate_cad_trigger 逻辑提取
    """
    # --- 产品名称：新表单将材料与产品拆开，旧 zzcl 仍可读取。 ---
    product_name = (req.product_name or "").strip() or "不锈钢镀铜门"
    material = (req.material or "").strip()
    product_display = f"{material}的{product_name}" if material else ((req.zzcl or "").strip() or product_name)
    is_simple_product = product_name in SIMPLE_PRODUCT_NAMES
    is_sliding_door = product_name == "平移门"
    is_floor_spring_door = product_name == "地弹簧门"
    is_top_spring_door = product_name == "天弹簧门"
    is_spring_door = is_floor_spring_door or is_top_spring_door
    front_only = is_sliding_door or is_spring_door

    # --- 包套批注 ---
    def _format_handle_size(value: str):
        normalized = (value or "").lower().replace("×", "*").replace("x", "*")
        parts = [part.strip() for part in normalized.split("*") if part.strip()]
        if len(parts) != 2:
            return value.strip(), None
        try:
            a = float(parts[0])
            b = float(parts[1])
        except ValueError:
            return value.strip(), None
        width, height = min(a, b), max(a, b)
        def fmt(num: float):
            return str(int(num)) if num.is_integer() else str(num)
        return f"{fmt(width)}mm*{fmt(height)}mm", (width, height)

    overlap_front = req.overlap_front if req.overlap_front is not None else req.overlap
    overlap_back = req.overlap_back if req.overlap_back is not None else req.overlap
    overlap_front_lr = req.overlap_front_lr if req.overlap_front_lr is not None else overlap_front
    overlap_front_top = req.overlap_front_top if req.overlap_front_top is not None else overlap_front
    overlap_back_lr = req.overlap_back_lr if req.overlap_back_lr is not None else overlap_back
    overlap_back_top = req.overlap_back_top if req.overlap_back_top is not None else overlap_back
    current_note = req.sm
    frame_notes = []

    if req.has_outer:
        outer_w = req.trim_front_in
        frame_notes.append(
            f"外门套宽/压墙/左右压框/上压框={outer_w}/{outer_w - overlap_front_lr}/"
            f"{overlap_front_lr}/{overlap_front_top}mm"
        )
    elif req.has_outer_portal:
        pillar_w = req.outer_portal_pillar_width
        header_h = req.outer_portal_header_height
        frame_notes.append(
            "外门头门柱："
            f"门柱宽/门头高/左右压框/上压框={pillar_w}/{header_h}/{overlap_front_lr}/{overlap_front_top}mm"
        )
    elif req.has_outer_portal2:
        frame_notes.append(
            "外门头门柱："
            f"门柱宽/门头高/左右压框/上压框={req.outer_portal2_pillar_width}/"
            f"{req.outer_portal2_header_height}/{req.outer_portal2_lr_overlap}/"
            f"{req.outer_portal2_top_overlap}mm"
        )
    elif req.has_outer_landscape:
        frame_notes.append(
            "外门套一门一景："
            f"左景宽/压框={req.outer_landscape_left_width}/{req.outer_landscape_left_overlap}mm，"
            f"右景宽/压框={req.outer_landscape_right_width}/{req.outer_landscape_right_overlap}mm，"
            f"上景高/压框={req.outer_landscape_top_height}/{req.outer_landscape_top_overlap}mm"
        )

    if req.has_inner:
        inner_w = req.trim_back_in
        frame_notes.append(
            f"内门套宽/压墙/左右压框/上压框={inner_w}/{inner_w - overlap_back_lr}/"
            f"{overlap_back_lr}/{overlap_back_top}mm"
        )

    if req.handle_size.strip():
        handle_label, _handle_pair = _format_handle_size(req.handle_size)
        if req.zmls == "自制长拉手":
            frame_notes.append(f"自制长拉手尺寸为：{handle_label}")
        else:
            frame_notes.append(f"拉手尺寸={handle_label}")

    if req.glass_spec.strip():
        frame_notes.append(f"玻璃规格={req.glass_spec.strip()}")

    if req.frame_assembly:
        frame_notes.append(req.frame_assembly)
    if req.installation_method:
        frame_notes.append(req.installation_method)

    if is_simple_product:
        second_dimension = "长" if product_name in LENGTH_PRODUCT_NAMES else "高"
        frame_notes.append(f"产品规格：宽{req.dw}mm × {second_dimension}{req.dh}mm")

    if frame_notes:
        existing_lines = {line.strip() for line in current_note.splitlines()}
        note_line = "\n".join(dict.fromkeys(line for line in frame_notes if line not in existing_lines))
        final_note = "\n".join(part for part in (current_note, note_line) if part.strip())
    else:
        final_note = current_note
    door_type = "四开门" if req.door_type == "折叠四开门" else req.door_type
    resolved_mid_door_width = _resolve_mid_door_width(req, door_type)

    # --- 框宽解析 ---
    (left_small, left_big), (right_small, right_big), (fw_top_small, fw_top_big), (th_small, th_big) = _frame_sections(req.model_dump())

    # --- 框宽按开向分配：输入值只表示小/大，不再表示外/内 ---
    if _opening_selected(req.sel_nk, "内开"):
        # 内开时外侧（正面）用大值，内侧（背面）用小值。
        lwf, rwf = left_big, right_big
        lwb, rwb = left_small, right_small
        ftf, ftb = fw_top_big, fw_top_small
        thf, thb = th_big, th_small
    else:
        # 外开时内侧（背面）用大值，外侧（正面）用小值。
        lwf, rwf = left_small, right_small
        lwb, rwb = left_big, right_big
        ftf, ftb = fw_top_small, fw_top_big
        thf, thb = th_small, th_big

    dw = req.dw
    dh = req.dh

    # --- 见光尺寸反算 ---
    if req.use_light_size:
        dw, dh = _resolve_frame_dimensions(req.model_dump())

    is_hanging_threshold = is_sliding_door or is_spring_door or req.threshold_type == "吊脚" or req.has_dj
    effective_dj_height = 10 if (is_sliding_door or is_spring_door) else req.dj_height

    # --- 下槛处理 ---
    dj_val = ""
    djg_val = ""
    if is_hanging_threshold:
        dxk_val = ""
        gxk_val = ""
        pdk_val = ""
        dj_val = "√"
        djg_val = str(effective_dj_height or "")
    elif req.threshold_type == "平底槛":
        dxk_val = ""
        gxk_val = ""
        pdk_val = req.pdk
    else:
        parts = req.th_str.split("/")
        if len(parts) > 1:
            dxk_val = parts[0]
            gxk_val = parts[-1]
        else:
            dxk_val = parts[0]
            gxk_val = parts[0]
        pdk_val = ""

    # --- 门型中文名 ---
    if is_simple_product:
        dt_cn = product_name
    elif door_type == "两定两开":
        dt_cn = "两定两开门"
    else:
        dt_cn = door_type

    qh_val = ""
    if req.qh:
        qh_val = f"{req.qh} mm"

    mshd_number = float(req.mshd or 0)
    mshd_val = f"{mshd_number:g} mm"

    qc_height_val = 0
    if req.sel_qc != "无":
        qc_height_val = req.qc_height

    mm_height_val = 0
    if req.has_mm:
        mm_height_val = req.mm_height

    # --- info_map ---
    info_map = {
        "TT": normalize_order_title(req.order_title),
        "DHDW": req.dhdw, "GDMC": req.gdmc, "ZZCL": product_display, "CPMC": product_display,
        "DHRQ": req.dhrq, "DDH": req.ddh, "SL": req.sl,
        "YS": req.ys, "ZMLS": req.zmls, "FMLS": req.fmls,
        "ST": req.st_val, "ZWS": req.fingerprint_lock,
        "PZSL": req.hysl, "HYSL": req.hysl, "QH": qh_val,
        "MSHD": mshd_val, "HHXD": req.hhxd, "BZ": final_note,
        "DOOR_TYPE": door_type, "MOTHER_DOOR_WIDTH": req.mother_door_width,
        "MID_DOOR_WIDTH": resolved_mid_door_width, "MID_CLEAR_WIDTH": req.mid_clear_width or 0,
        "PILLAR_WIDTH_STR": req.pillar_width_str,
        "HAS_PILLAR": req.has_pillar, "KQJG": req.sel_hys, "HYYS": req.sel_hys,
        "DXK": dxk_val, "GXK": gxk_val, "PXK": pdk_val, "DJ": dj_val, "DJG": djg_val, "MX": dt_cn,
        "QC_HEIGHT": qc_height_val, "HAS_MM": req.has_mm, "MM_HEIGHT": mm_height_val,
        "QC_SHAPE": req.qc_shape,
        "QC_GLASS_STYLE": req.qc_glass_style,
        "IS_ARCH_DOOR": req.is_arch_door,
        "ARCH_SPRING_HEIGHT": req.arch_spring_height,
        "IS_INTEGRATED_DOOR": req.is_integrated_door,
        "INTEGRATED_PANEL_HEIGHT": req.integrated_panel_height,
        "INTEGRATED_PRESS_TOP_RAIL": req.integrated_press_top_rail,
        "INTEGRATED_GLASS_BOTTOM_RAIL": req.integrated_glass_bottom_rail,
        "INTEGRATED_GLASS_HEIGHT": req.integrated_glass_height,
        "ZMKS": req.zmks, "FMKS": req.fmks,
        "TRIM_STYLE_OUTER": req.trim_style_outer,
        "TRIM_STYLE_INNER": req.trim_style_inner,
        "PANEL_PRESET": req.panel_preset,
        "DOOR_PANEL_STYLE": req.door_panel_style,
        "BACK_PANEL_SAME_AS_FRONT": req.back_panel_same_as_front,
        "BACK_DOOR_PANEL_STYLE": req.back_door_panel_style,
        "CHILD_DOOR_PANEL_STYLE": req.child_door_panel_style,
        "CHILD_BACK_SAME_AS_FRONT": req.child_back_same_as_front,
        "CHILD_BACK_DOOR_PANEL_STYLE": req.child_back_door_panel_style,
        "PANEL_LOCK_OFFSET_X": req.panel_lock_offset_x,
        "PANEL_HINGE_OFFSET_Y": req.panel_hinge_offset_y,
        "PANEL_MIDDLE_OFFSET_Z": req.panel_middle_offset_z,
        "PANEL_PLUS_OFFSET_A": req.panel_plus_offset_a,
        "PANEL_PLUS_OFFSET_B": req.panel_plus_offset_b,
        "PANEL_THREE_COL_A": req.panel_three_col_a,
        "PANEL_THREE_COL_B": req.panel_three_col_b,
        "PANEL_THREE_COL_C": req.panel_three_col_c,
        "PANEL_FILL_A": req.panel_fill_a,
        "PANEL_FILL_B": req.panel_fill_b,
        "PANEL_FILL_C": req.panel_fill_c,
        "PANEL_DISC_RADIUS": req.panel_disc_radius,
        "PANEL_DISC_STYLE": req.panel_disc_style,
        "PANEL_DISC_CENTER_HEIGHT": req.panel_disc_center_height,
        "PANEL_DISC_OUTER_FILL": req.panel_disc_outer_fill,
        "PANEL_BORDER_INSET": req.panel_border_inset,
        "PANEL_THREE_SIDE_LOCK_OFFSET": req.panel_three_side_lock_offset,
        "PANEL_THREE_SIDE_INSET": req.panel_three_side_inset,
        "PANEL_B2_GLASS_STYLE": req.panel_b2_glass_style,
        "PANEL_B4_GLASS_STYLE": req.panel_b4_glass_style,
        "BACK_PANEL_LOCK_OFFSET_X": req.back_panel_lock_offset_x,
        "BACK_PANEL_HINGE_OFFSET_Y": req.back_panel_hinge_offset_y,
        "BACK_PANEL_MIDDLE_OFFSET_Z": req.back_panel_middle_offset_z,
        "BACK_PANEL_PLUS_OFFSET_A": req.back_panel_plus_offset_a,
        "BACK_PANEL_PLUS_OFFSET_B": req.back_panel_plus_offset_b,
        "BACK_PANEL_THREE_COL_A": req.back_panel_three_col_a,
        "BACK_PANEL_THREE_COL_B": req.back_panel_three_col_b,
        "BACK_PANEL_THREE_COL_C": req.back_panel_three_col_c,
        "BACK_PANEL_FILL_A": req.back_panel_fill_a,
        "BACK_PANEL_FILL_B": req.back_panel_fill_b,
        "BACK_PANEL_FILL_C": req.back_panel_fill_c,
        "BACK_PANEL_DISC_RADIUS": req.back_panel_disc_radius,
        "BACK_PANEL_DISC_STYLE": req.back_panel_disc_style,
        "BACK_PANEL_DISC_CENTER_HEIGHT": req.back_panel_disc_center_height,
        "BACK_PANEL_DISC_OUTER_FILL": req.back_panel_disc_outer_fill,
        "BACK_PANEL_BORDER_INSET": req.back_panel_border_inset,
        "BACK_PANEL_THREE_SIDE_LOCK_OFFSET": req.back_panel_three_side_lock_offset,
        "BACK_PANEL_THREE_SIDE_INSET": req.back_panel_three_side_inset,
        "BACK_PANEL_B2_GLASS_STYLE": req.back_panel_b2_glass_style,
        "BACK_PANEL_B4_GLASS_STYLE": req.back_panel_b4_glass_style,
        "CHILD_PANEL_LOCK_OFFSET_X": req.child_panel_lock_offset_x,
        "CHILD_PANEL_HINGE_OFFSET_Y": req.child_panel_hinge_offset_y,
        "CHILD_PANEL_MIDDLE_OFFSET_Z": req.child_panel_middle_offset_z,
        "CHILD_PANEL_PLUS_OFFSET_A": req.child_panel_plus_offset_a,
        "CHILD_PANEL_PLUS_OFFSET_B": req.child_panel_plus_offset_b,
        "CHILD_PANEL_THREE_COL_A": req.child_panel_three_col_a,
        "CHILD_PANEL_THREE_COL_B": req.child_panel_three_col_b,
        "CHILD_PANEL_THREE_COL_C": req.child_panel_three_col_c,
        "CHILD_PANEL_FILL_A": req.child_panel_fill_a,
        "CHILD_PANEL_FILL_B": req.child_panel_fill_b,
        "CHILD_PANEL_FILL_C": req.child_panel_fill_c,
        "CHILD_PANEL_DISC_RADIUS": req.child_panel_disc_radius,
        "CHILD_PANEL_DISC_STYLE": req.child_panel_disc_style,
        "CHILD_PANEL_DISC_CENTER_HEIGHT": req.child_panel_disc_center_height,
        "CHILD_PANEL_DISC_OUTER_FILL": req.child_panel_disc_outer_fill,
        "CHILD_PANEL_BORDER_INSET": req.child_panel_border_inset,
        "CHILD_PANEL_THREE_SIDE_LOCK_OFFSET": req.child_panel_three_side_lock_offset,
        "CHILD_PANEL_THREE_SIDE_INSET": req.child_panel_three_side_inset,
        "CHILD_PANEL_B2_GLASS_STYLE": req.child_panel_b2_glass_style,
        "CHILD_PANEL_B4_GLASS_STYLE": req.child_panel_b4_glass_style,
        "CHILD_GLASS_LINE_INSET": req.child_glass_line_inset,
        "CHILD_GLASS_LINE_SPACING": req.child_glass_line_spacing,
        "CHILD_BACK_PANEL_LOCK_OFFSET_X": req.child_back_panel_lock_offset_x,
        "CHILD_BACK_PANEL_HINGE_OFFSET_Y": req.child_back_panel_hinge_offset_y,
        "CHILD_BACK_PANEL_MIDDLE_OFFSET_Z": req.child_back_panel_middle_offset_z,
        "CHILD_BACK_PANEL_PLUS_OFFSET_A": req.child_back_panel_plus_offset_a,
        "CHILD_BACK_PANEL_PLUS_OFFSET_B": req.child_back_panel_plus_offset_b,
        "CHILD_BACK_PANEL_THREE_COL_A": req.child_back_panel_three_col_a,
        "CHILD_BACK_PANEL_THREE_COL_B": req.child_back_panel_three_col_b,
        "CHILD_BACK_PANEL_THREE_COL_C": req.child_back_panel_three_col_c,
        "CHILD_BACK_PANEL_FILL_A": req.child_back_panel_fill_a,
        "CHILD_BACK_PANEL_FILL_B": req.child_back_panel_fill_b,
        "CHILD_BACK_PANEL_FILL_C": req.child_back_panel_fill_c,
        "CHILD_BACK_PANEL_DISC_RADIUS": req.child_back_panel_disc_radius,
        "CHILD_BACK_PANEL_DISC_STYLE": req.child_back_panel_disc_style,
        "CHILD_BACK_PANEL_DISC_CENTER_HEIGHT": req.child_back_panel_disc_center_height,
        "CHILD_BACK_PANEL_DISC_OUTER_FILL": req.child_back_panel_disc_outer_fill,
        "CHILD_BACK_PANEL_BORDER_INSET": req.child_back_panel_border_inset,
        "CHILD_BACK_PANEL_THREE_SIDE_LOCK_OFFSET": req.child_back_panel_three_side_lock_offset,
        "CHILD_BACK_PANEL_THREE_SIDE_INSET": req.child_back_panel_three_side_inset,
        "CHILD_BACK_PANEL_B2_GLASS_STYLE": req.child_back_panel_b2_glass_style,
        "CHILD_BACK_PANEL_B4_GLASS_STYLE": req.child_back_panel_b4_glass_style,
        "CHILD_BACK_GLASS_LINE_INSET": req.child_back_glass_line_inset,
        "CHILD_BACK_GLASS_LINE_SPACING": req.child_back_glass_line_spacing,
        "GLASS_LINE_INSET": req.glass_line_inset,
        "GLASS_LINE_SPACING": req.glass_line_spacing,
        "HANDLE_SIZE": req.handle_size,
        "FINGERPRINT_LOCK": req.fingerprint_lock,
    }

    if is_simple_product:
        for key in (
            "ZMLS", "FMLS", "ST", "ZWS", "PZSL", "HYSL", "QH", "MSHD", "KQJG", "HYYS", "DXK", "GXK", "PXK", "DJ", "DJG",
            "QC_HEIGHT", "MM_HEIGHT", "ZMKS", "FMKS", "TRIM_STYLE_OUTER", "TRIM_STYLE_INNER", "PANEL_PRESET",
        ):
            info_map[key] = "/"

    # --- check_map ---
    out_mark = "√" if req.has_outer or req.has_outer_landscape else ""
    outer_portal_mark = "√" if req.has_outer_portal or req.has_outer_portal2 else ""
    in_mark = "√" if req.has_inner else ""
    nk_mark = "√" if _opening_selected(req.sel_nk, "内开") else ""
    wk_mark = "√" if _opening_selected(req.sel_nk, "外开") else ""
    kxr_mark = "√" if _opening_selected(req.sel_kx, "右开") else ""
    kxl_mark = "√" if _opening_selected(req.sel_kx, "左开") else ""

    lz_y, lz_n = ("√", "") if req.has_pillar else ("", "√")
    mm_y, mm_n = ("√", "") if req.has_mm else ("", "√")

    qc_g = "√" if req.sel_qc == "玻璃" else ""
    qc_s = "√" if req.sel_qc == "封闭" else ""

    bz_q = "√" if req.sel_bz == "全包" else ""
    bz_m = "√" if req.sel_bz == "木箱" else ""

    gdk_m = "√" if req.threshold_type == "高低槛" else ""
    pdk_m = "√" if req.threshold_type == "平底槛" else ""
    dj_m = "√" if req.threshold_type == "吊脚" or req.has_dj else ""

    check_map = {
        "kx": req.sel_kx, "nk": req.sel_nk, "qc": req.sel_qc,
        "lz": "有" if req.has_pillar else "无",
        "bz": req.sel_bz, "hys": req.sel_hys,
        "mm": "有" if req.has_mm else "无",
        "OUTER": out_mark, "INNER": in_mark,
        "OUTER_PORTAL": outer_portal_mark,
        "NK": nk_mark, "WK": wk_mark,
        "KX_RIGHT": kxr_mark, "KX_LEFT": kxl_mark,
        "LZ_YES": lz_y, "LZ_NO": lz_n,
        "MM_YES": mm_y, "MM_NO": mm_n,
        "QC_GLASS": qc_g, "QC_SEAL": qc_s,
        "BZ_QB": bz_q, "BZ_MX": bz_m,
        "GDK": gdk_m, "PDK": pdk_m, "DJ": dj_m,
        "threshold": req.threshold_type,
    }

    # --- draw_params ---
    trim_f = req.trim_front_in if req.has_outer else (req.outer_portal_pillar_width if req.has_outer_portal else (req.outer_portal2_pillar_width if req.has_outer_portal2 else (req.outer_landscape_left_width if req.has_outer_landscape else 0)))
    trim_f_right = req.trim_front_in if req.has_outer else (req.outer_portal_pillar_width if req.has_outer_portal else (req.outer_portal2_pillar_width if req.has_outer_portal2 else (req.outer_landscape_right_width if req.has_outer_landscape else 0)))
    trim_f_top = req.trim_front_in if req.has_outer else (req.outer_portal_header_height if req.has_outer_portal else (req.outer_portal2_header_height if req.has_outer_portal2 else (req.outer_landscape_top_height if req.has_outer_landscape else 0)))
    trim_b = req.trim_back_in if req.has_inner else 0

    draw_params = {
        "reference_patterns": {key: value.model_dump(mode="json") for key, value in req.reference_patterns.items()},
        "dw": dw, "dh": dh,
        "left_width_front": lwf, "right_width_front": rwf,
        "left_width_back": lwb, "right_width_back": rwb,
        "fw_top_front": ftf, "fw_top_back": ftb,
        "th_front": thf, "th_back": thb,
        "has_dj": is_hanging_threshold,
        "dj_height": effective_dj_height,
        "trim_front": trim_f, "trim_front_right": trim_f_right, "trim_front_top": trim_f_top, "trim_back": trim_b, "trim_back_top": trim_b,
        "has_outer_portal": req.has_outer_portal,
        "has_outer_portal2": req.has_outer_portal2,
        "has_outer_landscape": req.has_outer_landscape,
        "overlap": req.overlap,
        "overlap_front": overlap_front,
        "overlap_back": overlap_back,
        "overlap_front_lr": overlap_front_lr,
        "overlap_front_top": overlap_front_top,
        "overlap_back_lr": overlap_back_lr,
        "overlap_back_top": overlap_back_top,
        "outer_portal2_lr_overlap": req.outer_portal2_lr_overlap,
        "outer_portal2_top_overlap": req.outer_portal2_top_overlap,
        "outer_landscape_left_overlap": req.outer_landscape_left_overlap,
        "outer_landscape_right_overlap": req.outer_landscape_right_overlap,
        "outer_landscape_top_overlap": req.outer_landscape_top_overlap,
        "door_type": door_type,
        "product_name": product_name,
        "front_only": front_only,
        "sliding_overlap": max(0, float(req.sliding_overlap or 0)),
        "mother_door_width": req.mother_door_width,
        "mid_door_width": resolved_mid_door_width,
        "mid_clear_width": req.mid_clear_width or 0,
        "pillar_width_str": req.pillar_width_str,
        "has_pillar": req.has_pillar,
        "kx": req.sel_kx, "nk": req.sel_nk,
        "qc": req.sel_qc, "qc_height": qc_height_val, "qc_shape": req.qc_shape,
        "qc_glass_style": req.qc_glass_style,
        "is_arch_door": req.is_arch_door,
        "arch_spring_height": req.arch_spring_height,
        "is_integrated_door": req.is_integrated_door,
        "integrated_panel_height": req.integrated_panel_height,
        "integrated_press_top_rail": req.integrated_press_top_rail,
        "integrated_glass_bottom_rail": req.integrated_glass_bottom_rail,
        "integrated_glass_height": req.integrated_glass_height,
        "has_mm": req.has_mm, "mm_height": mm_height_val,
        "hys": req.sel_hys, "hysl": req.hysl,
        "lock_type": "暗装磁力锁" if req.st_val == "暗转磁力锁" else req.st_val,
        # 间隙：优先使用新独立字段，回退到旧字符串格式
        "left_right_gap": (req.left_gap, req.right_gap) if (req.left_gap or req.right_gap) else parse_gap_str(req.left_right_gap_str, 0),
        "top_bottom_gap": (req.top_gap, req.bottom_gap) if (req.top_gap or req.bottom_gap) else parse_gap_str(req.top_bottom_gap_str, 0),
        "middle_gap": req.middle_gap,
        "use_light_size": req.use_light_size,
        "mark_light_size": req.mark_light_size,
        "mark_light_width": req.mark_light_width,
        "mark_light_height": req.mark_light_height,
        "mark_inner_width": req.mark_inner_width,
        "mark_inner_height": req.mark_inner_height,
        "light_w": req.light_w, "light_h": req.light_h,
        "zmls": req.zmls, "fmls": req.fmls,
        "zmks": req.zmks,
        "fmks": req.fmks,
        "trim_style_outer": req.trim_style_outer,
        "trim_style_inner": req.trim_style_inner,
        "panel_preset": req.panel_preset,
        "door_panel_style": req.door_panel_style,
        "back_panel_same_as_front": req.back_panel_same_as_front,
        "back_door_panel_style": req.back_door_panel_style,
        "child_door_panel_style": req.child_door_panel_style,
        "child_back_same_as_front": req.child_back_same_as_front,
        "child_back_door_panel_style": req.child_back_door_panel_style,
        "panel_lock_offset_x": req.panel_lock_offset_x,
        "panel_hinge_offset_y": req.panel_hinge_offset_y,
        "panel_middle_offset_z": req.panel_middle_offset_z,
        "panel_plus_offset_a": req.panel_plus_offset_a,
        "panel_plus_offset_b": req.panel_plus_offset_b,
        "panel_three_col_a": req.panel_three_col_a,
        "panel_three_col_b": req.panel_three_col_b,
        "panel_three_col_c": req.panel_three_col_c,
        "panel_fill_a": req.panel_fill_a,
        "panel_fill_b": req.panel_fill_b,
        "panel_fill_c": req.panel_fill_c,
        "panel_disc_radius": req.panel_disc_radius,
        "panel_disc_style": req.panel_disc_style,
        "panel_disc_center_height": req.panel_disc_center_height,
        "panel_disc_outer_fill": req.panel_disc_outer_fill,
        "panel_border_inset": req.panel_border_inset,
        "panel_three_side_lock_offset": req.panel_three_side_lock_offset,
        "panel_three_side_inset": req.panel_three_side_inset,
        "panel_horizontal_a_height": req.panel_horizontal_a_height,
        "panel_horizontal_b_height": req.panel_horizontal_b_height,
        "panel_b2_glass_style": req.panel_b2_glass_style,
        "panel_b4_glass_style": req.panel_b4_glass_style,
        "back_panel_lock_offset_x": req.back_panel_lock_offset_x,
        "back_panel_hinge_offset_y": req.back_panel_hinge_offset_y,
        "back_panel_middle_offset_z": req.back_panel_middle_offset_z,
        "back_panel_plus_offset_a": req.back_panel_plus_offset_a,
        "back_panel_plus_offset_b": req.back_panel_plus_offset_b,
        "back_panel_three_col_a": req.back_panel_three_col_a,
        "back_panel_three_col_b": req.back_panel_three_col_b,
        "back_panel_three_col_c": req.back_panel_three_col_c,
        "back_panel_fill_a": req.back_panel_fill_a,
        "back_panel_fill_b": req.back_panel_fill_b,
        "back_panel_fill_c": req.back_panel_fill_c,
        "back_panel_disc_radius": req.back_panel_disc_radius,
        "back_panel_disc_style": req.back_panel_disc_style,
        "back_panel_disc_center_height": req.back_panel_disc_center_height,
        "back_panel_disc_outer_fill": req.back_panel_disc_outer_fill,
        "back_panel_border_inset": req.back_panel_border_inset,
        "back_panel_three_side_lock_offset": req.back_panel_three_side_lock_offset,
        "back_panel_three_side_inset": req.back_panel_three_side_inset,
        "back_panel_horizontal_a_height": req.back_panel_horizontal_a_height,
        "back_panel_horizontal_b_height": req.back_panel_horizontal_b_height,
        "back_panel_b2_glass_style": req.back_panel_b2_glass_style,
        "back_panel_b4_glass_style": req.back_panel_b4_glass_style,
        "child_panel_lock_offset_x": req.child_panel_lock_offset_x,
        "child_panel_hinge_offset_y": req.child_panel_hinge_offset_y,
        "child_panel_middle_offset_z": req.child_panel_middle_offset_z,
        "child_panel_plus_offset_a": req.child_panel_plus_offset_a,
        "child_panel_plus_offset_b": req.child_panel_plus_offset_b,
        "child_panel_three_col_a": req.child_panel_three_col_a,
        "child_panel_three_col_b": req.child_panel_three_col_b,
        "child_panel_three_col_c": req.child_panel_three_col_c,
        "child_panel_fill_a": req.child_panel_fill_a,
        "child_panel_fill_b": req.child_panel_fill_b,
        "child_panel_fill_c": req.child_panel_fill_c,
        "child_panel_disc_radius": req.child_panel_disc_radius,
        "child_panel_disc_style": req.child_panel_disc_style,
        "child_panel_disc_center_height": req.child_panel_disc_center_height,
        "child_panel_disc_outer_fill": req.child_panel_disc_outer_fill,
        "child_panel_border_inset": req.child_panel_border_inset,
        "child_panel_three_side_lock_offset": req.child_panel_three_side_lock_offset,
        "child_panel_three_side_inset": req.child_panel_three_side_inset,
        "child_panel_horizontal_a_height": req.child_panel_horizontal_a_height,
        "child_panel_horizontal_b_height": req.child_panel_horizontal_b_height,
        "child_panel_b2_glass_style": req.child_panel_b2_glass_style,
        "child_panel_b4_glass_style": req.child_panel_b4_glass_style,
        "child_glass_line_inset": req.child_glass_line_inset,
        "child_glass_line_spacing": req.child_glass_line_spacing,
        "child_back_panel_lock_offset_x": req.child_back_panel_lock_offset_x,
        "child_back_panel_hinge_offset_y": req.child_back_panel_hinge_offset_y,
        "child_back_panel_middle_offset_z": req.child_back_panel_middle_offset_z,
        "child_back_panel_plus_offset_a": req.child_back_panel_plus_offset_a,
        "child_back_panel_plus_offset_b": req.child_back_panel_plus_offset_b,
        "child_back_panel_three_col_a": req.child_back_panel_three_col_a,
        "child_back_panel_three_col_b": req.child_back_panel_three_col_b,
        "child_back_panel_three_col_c": req.child_back_panel_three_col_c,
        "child_back_panel_fill_a": req.child_back_panel_fill_a,
        "child_back_panel_fill_b": req.child_back_panel_fill_b,
        "child_back_panel_fill_c": req.child_back_panel_fill_c,
        "child_back_panel_disc_radius": req.child_back_panel_disc_radius,
        "child_back_panel_disc_style": req.child_back_panel_disc_style,
        "child_back_panel_disc_center_height": req.child_back_panel_disc_center_height,
        "child_back_panel_disc_outer_fill": req.child_back_panel_disc_outer_fill,
        "child_back_panel_border_inset": req.child_back_panel_border_inset,
        "child_back_panel_three_side_lock_offset": req.child_back_panel_three_side_lock_offset,
        "child_back_panel_three_side_inset": req.child_back_panel_three_side_inset,
        "child_back_panel_horizontal_a_height": req.child_back_panel_horizontal_a_height,
        "child_back_panel_horizontal_b_height": req.child_back_panel_horizontal_b_height,
        "child_back_panel_b2_glass_style": req.child_back_panel_b2_glass_style,
        "child_back_panel_b4_glass_style": req.child_back_panel_b4_glass_style,
        "child_back_glass_line_inset": req.child_back_glass_line_inset,
        "child_back_glass_line_spacing": req.child_back_glass_line_spacing,
        "glass_line_inset": req.glass_line_inset,
        "glass_line_spacing": req.glass_line_spacing,
        "back_glass_line_inset": req.back_glass_line_inset,
        "back_glass_line_spacing": req.back_glass_line_spacing,
        "handle_size": req.handle_size,
        "fingerprint_lock": req.fingerprint_lock,
        "enable_occlusion": req.enable_occlusion,
        "simple_product": is_simple_product,
    }

    return info_map, check_map, draw_params


@app.post("/api/quotes/trim-metrics")
def quote_trim_metrics(
    req: CADRequest,
    current_user: Dict = Depends(require_roles(*ENTRY_ROLES)),
):
    """Calculate quote areas from the exact trim contours used by CAD."""
    _info_map, _check_map, draw_params = build_cad_params(req)
    outer, inner, lintel_target = calculate_quote_trim_metrics(draw_params)

    invalid = [geometry.error for geometry in (outer, inner) if not geometry.valid]
    if invalid:
        raise HTTPException(status_code=422, detail="；".join(dict.fromkeys(invalid)))

    return {
        "source": "cad-trim-contour-v1",
        "lintelTarget": lintel_target,
        "outer": outer.to_quote_dict(),
        "inner": inner.to_quote_dict(),
    }


app.state.weixin_trim_metrics = lambda form: quote_trim_metrics(CADRequest(**form))


# ===================== API: CAD 图纸生成 =====================
@app.post("/api/generate_cad")
def generate_cad(req: CADRequest, current_user: Dict = Depends(get_current_user)):
    """
    接收表单数据，调用 ezdxf 读取 template.dxf 生成图纸，
    并完整返回已生成的 .dxf 文件及其长度。
    """
    _validate_task_params(req.model_dump())
    try:
        key, dxf_bytes, cache_hit = _cached_cad(req)
        download_bytes, download_hit = _cached_cad_download(key, dxf_bytes)
    except Exception as exc:
        _raise_cad_error("DXF 生成", exc)
    # 文件名 URL 编码（RFC 5987），避免中文导致的 latin-1 编码错误
    ts = shanghai_now().strftime("%Y%m%d")
    safe_customer = "".join(
        ch for ch in (req.dhdw or "未命名").strip()
        if ch not in '\\/:*?"<>|' and not ch.isspace()
    ) or "未命名"
    raw_filename = f"{safe_customer}{ts}.dxf"
    encoded_filename = quote(raw_filename)
    ascii_filename = "drawing.dxf"

    return Response(
        content=download_bytes,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_filename}"; '
                f"filename*=UTF-8''{encoded_filename}"
            ),
            "X-CAD-Cache": "HIT" if cache_hit else "MISS",
            "X-CAD-Download-Cache": "HIT" if download_hit else "MISS",
            **_cad_layout_headers(key),
        }
    )


# ===================== API: 用户登录 =====================
@app.post("/api/generate_cad_preview")
def generate_cad_preview(req: CADRequest, doors_only: bool = False, current_user: Dict = Depends(get_current_user)):
    """
    Reuse the CAD export path and render the generated DXF as an SVG preview.
    """
    _validate_task_params(req.model_dump())
    try:
        key, dxf_bytes, cad_cache_hit = _cached_cad(req)
    except Exception as exc:
        _raise_cad_error("DXF 生成", exc)
    try:
        svg, svg_cache_hit = _cached_cad_svg(key, dxf_bytes, doors_only=doors_only)
    except Exception as exc:
        _raise_cad_error("DXF 预览转换", exc)

    return Response(
        content=svg,
        media_type="image/svg+xml",
        headers={
            "Cache-Control": "no-store",
            "X-CAD-Cache": "HIT" if cad_cache_hit else "MISS",
            "X-CAD-Preview-Cache": "HIT" if svg_cache_hit else "MISS",
            **_cad_layout_headers(key),
        },
    )


def _weixin_sheet(form: dict) -> bytes:
    key, source, _ = _cached_cad(CADRequest(**form))
    result, _ = _cached_cad_sheet_jpg(key, source)
    return result["content"]


def _render_cad_bytes(params: dict) -> bytes:
    # Only the AI input is a visible projection. Keep the drawing, print
    # preference and original dimensions intact, including on existing tasks.
    request = CADRequest(**{**params, "enable_occlusion": True})
    return _cached_cad(request)[1]


def _weixin_side(form: dict, side: str) -> bytes:
    from rendering.cad_line_art import side_line_art_png
    return side_line_art_png(_render_cad_bytes(form).decode("utf-8"), side)


def _weixin_order(form: dict, images: dict) -> bytes:
    from rendering.cad_order import compose_order
    key, source, _ = _cached_cad(CADRequest(**form))
    result, _ = _cached_cad_sheet_jpg(key, source)
    with _sheet_plot_lock:
        return compose_order(source.decode("utf-8"), result, images)


app.state.render_weixin_sheet = _weixin_sheet
app.state.render_weixin_side = _weixin_side
app.state.render_weixin_order = _weixin_order


@app.post("/api/generate_cad_jpg")
def generate_cad_jpg(req: CADRequest, current_user: Dict = Depends(get_current_user)):
    """Render the generated DXF directly to a printable order-sheet JPEG."""
    _validate_task_params(req.model_dump())
    try:
        key, dxf_bytes, cad_cache_hit = _cached_cad(req)
        result, jpg_cache_hit = _cached_cad_sheet_jpg(key, dxf_bytes)
    except Exception as exc:
        _raise_cad_error("CAD 打印 JPG 导出", exc)

    safe_customer = "".join(
        ch for ch in (req.dhdw or "未命名").strip()
        if ch not in '\\/:*?"<>|' and not ch.isspace()
    ) or "未命名"
    filename = quote(f"{safe_customer}-线稿.jpg")
    return Response(
        content=result["content"],
        media_type="image/jpeg",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "X-CAD-Cache": "HIT" if cad_cache_hit else "MISS",
            "X-CAD-JPG-Cache": "HIT" if jpg_cache_hit else "MISS",
            "X-CAD-JPG-Bounds": "ORDER_FORM" if result["usedOrderForm"] else "FALLBACK",
            "X-CAD-JPG-Size": f'{result["width"]}x{result["height"]}',
            "X-CAD-JPG-Plot": result.get("plotProfile", ""),
            **_cad_layout_headers(key),
        },
    )


@app.get("/api/render/line-art/tasks/{task_id}")
def get_task_line_art(task_id: str, current_user: Dict = Depends(get_current_user)):
    task = task_db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="图纸项目不存在")
    try:
        dxf_bytes = _render_cad_bytes(task.get("params") or {})
        views = export_dxf_line_art(dxf_bytes.decode("utf-8"))
    except Exception as exc:
        logger.exception("Task CAD line-art export failed")
        raise HTTPException(status_code=422, detail=f"图纸线稿导出失败: {exc}") from exc
    return {
        "extraction": {
            "id": f"task-{task_id}",
            "sourceType": "task",
            "taskId": task_id,
            "front": views["front"],
            "back": views["back"],
            "reviewRequired": False,
            "warnings": [],
        }
    }


@app.post("/api/production/orders/from-task/{task_id}")
def release_production_order(
    task_id: str,
    req: ProductionReleaseRequest,
    current_user: Dict = Depends(require_permissions("production.sales")),
):
    """冻结一份终审通过的图纸，并下达一樘门的本地生产订单。"""
    if not LEGACY_PRODUCTION_ENABLED:
        raise HTTPException(status_code=410, detail="旧生产流程已停用，请使用门樘履约中心下达生产")
    task = task_db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="图纸任务不存在")
    if task.get("status") != "已通过":
        raise HTTPException(status_code=409, detail="图纸尚未终审通过，不能下达生产")

    params = task.get("params") or {}
    customer = str(params.get("dhdw") or task.get("customer") or "").strip()
    if not customer:
        raise HTTPException(status_code=400, detail="订货单位不能为空")
    required_fields = {
        "door_type": "门型",
        "dw": "门宽",
        "dh": "门高",
        "sel_kx": "左右开向",
        "sel_nk": "内外开向",
        "product_name": "产品名称",
        "zmks": "正面款式",
        "fmks": "反面款式",
    }
    missing = [label for key, label in required_fields.items() if params.get(key) in (None, "", 0)]
    if missing:
        raise HTTPException(status_code=400, detail=f"下达生产前请补充：{'、'.join(missing)}")

    quote_snapshot = None
    if req.include_quote and req.quote_id is not None:
        quote_snapshot = quote_db.get_by_id(req.quote_id)
        if not quote_snapshot:
            raise HTTPException(status_code=404, detail="选择的报价单不存在")

    source_revision = production_source_revision(task)
    try:
        _, dxf_bytes, _cache_hit = _cached_cad(CADRequest(**params))
        order = production_db.create_order(
            source_task_id=task_id,
            source_revision=source_revision,
            customer=customer,
            project=str(params.get("gdmc") or task.get("project") or "").strip(),
            due_date=req.due_date,
            sales_note=req.sales_note,
            include_quote=bool(quote_snapshot),
            task_snapshot=task,
            quote_snapshot=quote_snapshot,
            dxf_bytes=dxf_bytes,
            created_by=current_user["uid"],
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="该终审图纸已经下达过生产，请复制原生产订单") from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Release production order failed")
        raise HTTPException(status_code=500, detail=f"下达生产失败：{exc}") from exc
    sync = sync_order_to_erpnext(production_db, int(order["id"]))
    latest = production_db.get_order(int(order["id"])) or order
    if sync.get("status") == "已同步":
        return {"order": latest, "message": "生产订单已下达，并已同步至 ERPNext 草稿订单"}
    return {
        "order": latest,
        "message": "生产订单已冻结；ERPNext 尚未同步，可在生产管理中重试",
    }


@app.post("/api/login", response_model=LoginResponse)
def login(req: LoginRequest):
    user_info = user_db.authenticate(req.uid, req.pwd)
    if user_info:
        token = create_token(user_info["uid"])
        return LoginResponse(
            success=True,
            message="登录成功",
            user=public_user_info(user_info),
            token=token,
        )
    else:
        return LoginResponse(success=False, message="账号或密码错误！")


# ===================== API: 用户管理 =====================
@app.get("/api/users")
def list_users(current_user: Dict = Depends(require_super_admin)):
    """获取所有用户列表"""
    users = user_db.load_all_users()
    return {"users": public_users_map(users), "total": len(users)}


@app.post("/api/users")
def create_user(req: UserCreateRequest, current_user: Dict = Depends(require_super_admin)):
    """创建或更新用户"""
    if not req.uid or not req.name or not req.pwd:
        raise HTTPException(status_code=400, detail="请填写完整账号信息。")
    if req.uid == "admin":
        raise HTTPException(status_code=400, detail="内置 admin 账号不能通过普通创建接口覆盖")
    user_db.add_or_update_user(req.uid, req.pwd, req.role, req.name, req.permissions)
    return {"success": True, "message": f"成功保存账号: {req.uid}"}


@app.delete("/api/users/{uid}")
def delete_user(uid: str, current_user: Dict = Depends(require_super_admin)):
    """删除用户（admin 不可删）"""
    if uid == "admin":
        raise HTTPException(status_code=400, detail="系统内置管理员不可删除")
    user_db.delete_user(uid)
    return {"success": True, "message": f"已删除账号: {uid}"}


@app.put("/api/users/{uid}/reset-password")
def reset_password(uid: str, req: ResetPasswordRequest, current_user: Dict = Depends(require_super_admin)):
    """重置用户密码"""
    try:
        user_db.reset_password(uid, req.new_pwd)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"success": True, "message": f"已重置 {uid} 的密码"}


# ===================== API: 任务管理 =====================
@app.get("/api/tasks", response_model=TaskListResponse)
def list_tasks(date: Optional[str] = Query(None, description="按日期筛选 YYYY.MM.DD"),
               status: Optional[str] = Query(None, description="按状态筛选"),
               q: Optional[str] = Query(None, description="搜索关键词：客户/项目/订单号/编号/微信接单人"),
               limit: int = Query(50, ge=1, le=200, description="每页条数"),
               offset: int = Query(0, ge=0, description="偏移量"),
               compact: bool = False,
               current_user: Dict = Depends(get_current_user)):
    """获取任务列表，支持按日期/状态筛选 + 关键词搜索 + 分页（不返回 Base64 图片数据以优化性能）"""
    all_tasks = task_db.load_all_tasks()
    accounts = weixin_intake.legacy_task_accounts(all_tasks)
    filtered = []
    counts = dict.fromkeys(("待绘制", "待初审", "待终审", "待修改", "已通过"), 0)
    status_set = set(s.strip() for s in status.split(",")) if status else None
    normalized_date = normalize_task_date(date)
    for t in all_tasks:
        t = dict(t)
        if t["id"] in accounts:
            t["weixin_account"] = accounts[t["id"]]
        t.update(_task_summary_from_params(t.get("params") or {}))
        if normalized_date and normalize_task_date(t.get("date")) != normalized_date:
            continue
        if compact and t.get("status") in counts:
            counts[t["status"]] += 1
        if status_set and t.get("status") not in status_set:
            continue
        if q and not _task_matches_query(t, q):
            continue
        t.pop("ref_img_b64", None)
        t.pop("drawing_img_b64", None)
        filtered.append(t)
    total = len(filtered)
    page = filtered[offset:offset + limit]
    if compact:
        for task in page:
            task["params"] = {key: task["params"][key] for key in ("product_name", "dw", "dh", "ddh")
                              if key in (task.get("params") or {})}
            for key in ("history", "ref_images", "ref_text"):
                task.pop(key, None)
    return TaskListResponse(tasks=page, total=total, status_counts=counts if compact else {})


def _local_iso_date(value: object) -> Optional[datetime.date]:
    if not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=SHANGHAI_TZ)
        return parsed.astimezone(SHANGHAI_TZ).date()
    except (TypeError, ValueError):
        return None


@app.get("/api/tasks/overview")
def task_overview(current_user: Dict = Depends(get_current_user)):
    """Aggregate operational drawing metrics without returning task image payloads."""
    tasks = task_db.load_all_tasks()
    today = shanghai_now().date()
    dates = [today - datetime.timedelta(days=offset) for offset in range(13, -1, -1)]
    trend = {
        day: {"date": day.isoformat(), "label": f"{day.month}/{day.day}", "created": 0, "approved": 0}
        for day in dates
    }
    customer_counts: Counter[str] = Counter()
    door_type_counts: Counter[str] = Counter()
    status_counts: Counter[str] = Counter()
    today_created = 0

    for task in tasks:
        status_counts[str(task.get("status") or "未标记")] += 1
        customer = str(task.get("customer") or "").strip()
        door_type = str(task.get("door_type") or "").strip()
        if customer:
            customer_counts[customer] += 1
        if door_type:
            door_type_counts[door_type] += 1

        created_date = _local_iso_date(task.get("created_at"))
        approved_date = _local_iso_date(task.get("approved_at"))
        if created_date == today:
            today_created += 1
        if created_date in trend:
            trend[created_date]["created"] += 1
        if approved_date in trend:
            trend[approved_date]["approved"] += 1

    return {
        "total": len(tasks),
        "today_created": today_created,
        "status_counts": dict(status_counts),
        "trend": list(trend.values()),
        "customers": [{"name": name, "count": count} for name, count in customer_counts.most_common(8)],
        "door_types": [{"name": name, "count": count} for name, count in door_type_counts.most_common(8)],
    }


@app.get("/api/tasks/{task_id}", response_model=TaskResponse)
def get_task(task_id: str, current_user: Dict = Depends(get_current_user)):
    """获取单个任务详情"""
    task = task_db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    task = dict(task)
    if account := weixin_intake.legacy_task_accounts([task]).get(task_id):
        task["weixin_account"] = account
    task.update(_task_summary_from_params(task.get("params") or {}))
    return task


def _new_drawing_task(req: TaskCreateRequest):
    _validate_task_params(req.params)
    task_id = str(uuid.uuid4())[:8]
    created_at = shanghai_now().isoformat()
    return {
        "id": task_id,
        **_task_summary_from_params(req.params),
        "created_at": created_at,
        "approved_at": None,
        "status": "待绘制",
        "params": req.params,
        "ref_text": req.ref_text,
        "ref_images": req.ref_images,
        "drawing_img_b64": None,
        "review_feedback": "",
        "history": [],
        "quote_status": "未报价",
        "confirm_status": "未确认",
    }


@app.post("/api/tasks", response_model=TaskResponse)
def create_task(req: TaskCreateRequest, current_user: Dict = Depends(require_roles(*ENTRY_ROLES))):
    """创建新任务（录入员提交订单）"""
    new_task = _new_drawing_task(req)
    try:
        if req.weixin:
            weixin_intake.save_from_web(current_user["uid"], req.weixin, new_task, task_db)
        else:
            task_db.add_task(new_task)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # 返回完整任务（包含已还原的图片）
    return task_db.get_task(new_task["id"])


@app.post("/api/tasks/{task_id}/copy", response_model=TaskResponse)
def copy_task(task_id: str, current_user: Dict = Depends(require_roles(*TASK_ROLES))):
    """Create an independent drawing task from an existing input package."""
    source = task_db.get_task(task_id)
    if not source:
        raise HTTPException(status_code=404, detail="任务不存在")

    params = normalize_cad_options(copy.deepcopy(source.get("params") or {}))
    _validate_task_params(params)
    new_id = str(uuid.uuid4())[:8]
    new_task = {
        "id": new_id,
        **_task_summary_from_params(params),
        "created_at": shanghai_now().isoformat(),
        "approved_at": None,
        "status": "待绘制",
        "params": params,
        "ref_text": str(source.get("ref_text") or ""),
        "ref_images": copy.deepcopy(source.get("ref_images") or []),
        "drawing_img_b64": None,
        "review_feedback": "",
        "history": [],
        "quote_status": "未报价",
        "confirm_status": "未确认",
    }
    try:
        task_db.add_task(new_task)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return task_db.get_task(new_id)


def _build_history(old_params: Dict, new_params: Dict, user_name: str) -> Dict:
    """对比新旧params，生成单条修改记录"""
    changes = []
    for key in set(list(old_params.keys()) + list(new_params.keys())):
        old_val = old_params.get(key, "")
        new_val = new_params.get(key, "")
        if str(old_val) != str(new_val):
            changes.append({"field": key, "old": str(old_val), "new": str(new_val)})
    return {
        "modified_by": user_name,
        "modified_at": shanghai_now().strftime("%Y.%m.%d %H:%M:%S"),
        "changes": changes,
    }


def _sync_weixin_task(form, source, task_id, account, *, explicit_date=True):
    task = _new_drawing_task(TaskCreateRequest(params=form))
    task["weixin_account"] = account
    return task_db.save_weixin_task(task, source, task_id,
                                    lambda old, new: _build_history(old, new, "微信接单 · " + account),
                                    explicit_date=explicit_date)


app.state.sync_weixin_task = _sync_weixin_task


def _weixin_task_matches(task_id, source, form, explicit_date):
    return task_db.matches_weixin_task(task_id, source, TaskCreateRequest(params=form).params, explicit_date)


app.state.weixin_task_matches = _weixin_task_matches


def _save_weixin_quote(payload, source, key):
    def save():
        return quote_db.create(payload, weixin_request=key)

    task_id = payload["doorGroups"][0]["taskId"]
    if task_id and source.startswith("erp:"):
        return task_db.quote_weixin_task(task_id, source, save,
                                         read_only_match=lambda task: source == "erp:" + weixin_tasks.version(task))
    return task_db.quote_weixin_task(task_id, source, save) if task_id else save()


app.state.save_weixin_quote = _save_weixin_quote


@app.put("/api/tasks/{task_id}", response_model=TaskResponse)
def update_task(task_id: str, req: TaskUpdateRequest, current_user: Dict = Depends(require_roles(*TASK_ROLES))):
    """更新任务（状态流转、上传图纸、提交审核意见等）"""
    existing = task_db.get_task(task_id)
    if not existing:
        raise HTTPException(status_code=404, detail="任务不存在")

    update_data = {}
    if req.status is not None:
        update_data["status"] = req.status
        if req.status == "已通过" and existing.get("status") != "已通过" and not existing.get("approved_at"):
            update_data["approved_at"] = shanghai_now().isoformat()
    if req.params is not None:
        _validate_task_params(req.params)
        update_data["params"] = req.params
        # 表单修改后同步刷新汇总表字段（时间/客户/项目/门型/尺寸），避免汇总表停留旧值
        update_data.update(_task_summary_from_params(req.params))
        # 生成修改记录
        old_params = existing.get("params", {})
        history_entry = _build_history(old_params, req.params, current_user.get("name", current_user.get("uid", "")))
        if history_entry["changes"]:
            old_history = existing.get("history", [])
            update_data["history"] = old_history + [history_entry]
    if req.drawing_img_b64 is not None:
        update_data["drawing_img_b64"] = req.drawing_img_b64
    if req.review_feedback is not None:
        update_data["review_feedback"] = req.review_feedback
    if req.ref_text is not None:
        update_data["ref_text"] = req.ref_text
    if req.ref_images is not None:
        update_data["ref_images"] = req.ref_images
    if req.quote_status is not None:
        if req.quote_status not in {"未报价", "已报价"}:
            raise HTTPException(status_code=400, detail="报价状态只能是 未报价 或 已报价")
        update_data["quote_status"] = req.quote_status
    if req.confirm_status is not None:
        if req.confirm_status not in {"未确认", "已确认"}:
            raise HTTPException(status_code=400, detail="确认状态只能是 未确认 或 已确认")
        update_data["confirm_status"] = req.confirm_status

    try:
        task_db.update_task(task_id, update_data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return task_db.get_task(task_id)


@app.delete("/api/tasks/{task_id}")
def delete_task(task_id: str, current_user: Dict = Depends(require_roles(*TASK_ROLES))):
    """删除任务"""
    existing = task_db.get_task(task_id)
    if not existing:
        raise HTTPException(status_code=404, detail="任务不存在")
    try:
        if weixin_intake.DATABASE.is_file():
            weixin_intake.delete_linked_task(task_db, task_id, existing.get("weixin_source"))
        else:
            task_db.delete_task(task_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"success": True, "message": f"已删除任务: {task_id}"}


# ===================== 后台管理 =====================
@app.get("/api/admin/tasks")
def admin_list_all_tasks(current_user: Dict = Depends(require_roles(*TASK_ROLES))):
    """后台任务总览：返回订单数据（纯文本，不含 Base64 图片）。"""
    all_tasks = task_db.load_all_tasks()
    stripped = []
    for t in all_tasks:
        t = dict(t)
        t.pop("ref_img_b64", None)
        t.pop("drawing_img_b64", None)
        t.pop("weixin_source", None)
        t.pop("weixin_locked", None)
        stripped.append(t)
    return {"tasks": stripped, "total": len(stripped)}


# ===================== 认证相关 =====================
@app.get("/api/auth/verify")
def auth_verify(current_user: dict = Depends(get_current_user)):
    """验证 token 有效性，返回当前用户信息"""
    # 不返回密码哈希
    return {
        "uid": current_user["uid"],
        "role": current_user["role"],
        "name": current_user["name"],
        "default_module": current_user["default_module"],
        "permissions": current_user.get("permissions", []),
    }


# ===================== 下拉选项管理 =====================
import threading as _threading

_DROPDOWN_OPTIONS_PATH = os.path.join(DATA_DIR, "dropdown_options.json")
_dropdown_lock = _threading.Lock()
_DEFAULT_DROPDOWN_OPTIONS = {
    "DOOR_TYPES": ["单门", "对开门", "子母门", "两定两开", "四开门"],
    "KX_OPTIONS": ["左开", "右开"],
    "NK_OPTIONS": ["内开", "外开"],
    "MATERIALS": ["0.8的不锈钢镀铜", "1.0的不锈钢镀铜", "1.2的不锈钢镀铜", "0.8的纯铜", "1.0的纯铜", "1.2的纯铜", "纯铝"],
    "HANDLES": ["标配拉手", "A1022", "A635", "分体拉手", "铝雕拉手", "铝雕滑盖拉手", "铝雕长拉手", "自制长拉手", "背包拉手", "凹槽拉手", "凹槽拉手+灯带", "铝雕圆形拉手", "铝雕滑盖圆环拉手"],
    "PRODUCT_NAMES": ["不锈钢镀铜门", "纯铜门", "全铝门", "庭院门", "系统门", "平移门", "地弹簧门", "天弹簧门", "铝艺栅栏", "雨棚", "牌匾", "其他"],
    "LOCKS": ["连体锁", "霸王锁体", "标准锁体", "磁力锁", "暗装磁力锁"],
    "FINGERPRINT_LOCKS": ["", "无", "安志杰AF-12", "Q3指纹锁", "T5指纹锁", "客备指纹锁"],
    "HINGES": ["葫芦头合页", "可拆卸合页", "三维可调合页", "暗合页", "半钢暗合页", "全钢暗合页", "北京暗合页", "明合页暗装", "明合页", "电动开门机", "地弹簧", "天弹簧", "天地轴", "明合页+闭门器"],
    "GLASS_SPECS": ["10mm钢化玻璃", "10mm钢化超白玻璃", "10mm夹胶玻璃", "10mm普通白玻", "5+12+5中空钢化玻璃"],
    "TRIM_STYLES": list(TRIM_BLOCKS),
    "COLOR_PRESETS": ["2号色", "2.3号色", "2.5号色", "3号色", "6号色乱纹", "7号色乱纹"],
    "THRESHOLD_OPTIONS": ["高低槛", "平底槛", "吊脚"],
    "QC_OPTIONS": ["无", "玻璃", "封闭"],
    "BZ_OPTIONS": ["全包", "木箱"],
    "HYSL_OPTIONS": ["2个/扇", "3个/扇", "4个/扇", "5个/扇", "1套/扇", "1套/樘"],
}
_DROPDOWN_ALIASES = {
    "三位可调合页": "三维可调合页",
    "暗转磁力锁": "暗装磁力锁",
    "折叠四开门": "四开门",
}

_EMPTY_ALLOWED_DROPDOWNS = {"FINGERPRINT_LOCKS"}

def _normalize_dropdown_value(key: str, value) -> str:
    if key == "TRIM_STYLES":
        return normalize_trim(value)
    raw_text = str(value).strip()
    if key == "FINGERPRINT_LOCKS":
        if raw_text == "":
            return ""
        if raw_text == "客备":
            return "客备指纹锁"
    return _DROPDOWN_ALIASES.get(raw_text, raw_text).strip()

def _load_dropdown_options() -> dict:
    try:
        with open(_DROPDOWN_OPTIONS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def _save_dropdown_options(data: dict):
    os.makedirs(DATA_DIR, exist_ok=True)
    with _dropdown_lock:
        with open(_DROPDOWN_OPTIONS_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)


def _merge_dropdown_options(configured: dict) -> dict:
    merged = {}
    all_keys = list(_DEFAULT_DROPDOWN_OPTIONS.keys())
    for key in configured:
        if key not in all_keys:
            all_keys.append(key)

    # 锁体类型只保留真正的锁体：过滤掉历史误录入的合页/拉手/指纹锁/包装/气窗等选项
    other_category_values = set()
    for other_key in ("HINGES", "HANDLES", "FINGERPRINT_LOCKS", "BZ_OPTIONS", "QC_OPTIONS", "THRESHOLD_OPTIONS", "TRIM_STYLES"):
        for value in _DEFAULT_DROPDOWN_OPTIONS.get(other_key, []):
            other_category_values.add(value)
    lock_noise_keywords = ("合页", "拉手", "指纹", "气窗", "全包", "木箱", "包套")

    for key in all_keys:
        values = []
        for value in _DEFAULT_DROPDOWN_OPTIONS.get(key, []) + configured.get(key, []):
            text = _normalize_dropdown_value(key, value)
            if not (text or key in _EMPTY_ALLOWED_DROPDOWNS):
                continue
            if key == "LOCKS" and text not in _DEFAULT_DROPDOWN_OPTIONS.get("LOCKS", []):
                noisy = text in other_category_values or any(
                    text.startswith(item) for item in other_category_values if item
                ) or any(word in text for word in lock_noise_keywords)
                if noisy:
                    continue
            if text not in values:
                values.append(text)
        merged[key] = values
    return merged


@app.get("/api/admin/dropdown-options")
def get_dropdown_options(current_user: dict = Depends(get_current_user)):
    """获取所有下拉选项配置"""
    return {"options": _merge_dropdown_options(_load_dropdown_options())}


@app.put("/api/admin/dropdown-options")
def update_dropdown_options(data: dict, current_user: dict = Depends(require_super_admin)):
    """更新某个下拉选项列表（data: {KEY: [...]}）"""
    current = _load_dropdown_options()
    for key, values in data.items():
        if isinstance(values, list):
            current[key] = [_normalize_dropdown_value(key, v) for v in values]
    _save_dropdown_options(current)
    return {"options": _merge_dropdown_options(current)}


# ===================== 健康检查 =====================
@app.get("/api/health")
def health_check():
    return {"status": "ok", "service": "西州将军铜门 - 协同平台 API"}


# ===================== 启动入口 =====================
if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
