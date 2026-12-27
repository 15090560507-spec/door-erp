import base64
import copy
import logging
import os
import urllib.request
from io import BytesIO
from typing import Iterable

import numpy as np
from fastapi import HTTPException, UploadFile
from PIL import Image, ImageDraw, ImageFont, ImageOps
from psd_tools.constants import Compression

from .database import render_db
from .asset_categories import canonical_asset_category
from .database import utc_now_iso
from .image_geometry import encode_jpeg
from .layered_render import DxfGeometryValidationError
from .providers import ProviderError, RenderProviderRequest, get_provider
from .storage import RENDER_FILES_DIR, public_file_url, save_bytes

OUTPUT_IMAGE_COUNT = 1
logger = logging.getLogger(__name__)


def _resolve_render_size(render_mode: str, requested: str | None) -> str:
    value = str(requested or "").lower()
    if value in {"", "original", "auto"}:
        return "4k" if render_mode == "precise" else "2k"
    return value


def _effective_prompt(prompt: str, render_mode: str) -> str:
    mode_rule = "精准模式中部件位置和外轮廓必须严格服从已确认区域。" if render_mode == "precise" else "严格保持原门体比例、布局和部件位置。"
    policy = (
        "输出清晰、真实的门类产品效果图；"
        f"{mode_rule}"
        "最终图片不显示线稿、尺寸线、文字、标注箭头或辅助轮廓；"
        "玻璃和五金位于门扇表面上方，接缝仅表现为真实窄黑缝。"
    )
    return f"{prompt.strip()}\n{policy}" if prompt.strip() else policy


async def save_upload_info(file: UploadFile, role: str, subdir: str = "temp", category: str = "", asset_id: str = "") -> dict:
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail=f"{role} 文件为空")
    if not (file.content_type or "").startswith("image/"):
        raise HTTPException(status_code=400, detail=f"{role} 只支持图片")
    saved = save_bytes(content, file.filename or f"{role}.png", subdir)
    return {
        "id": saved["fileId"],
        "role": role,
        "category": category,
        "assetId": asset_id,
        "filePath": saved["filePath"],
        "thumbnailPath": saved["thumbnailPath"],
        "url": saved["url"],
        "thumbnailUrl": saved["thumbnailUrl"],
        "originalName": saved["originalName"],
        "mimeType": file.content_type or "image/png",
        "temporary": subdir != "library",
    }


async def create_asset_from_upload(file: UploadFile, name: str, category: str, tags: list[str], remark: str, favorite: bool) -> dict:
    file_info = await save_upload_info(file, "library_asset", "library", category)
    return render_db.create_asset({
        "name": name or file_info["originalName"],
        "category": category or "其他",
        "filePath": file_info["filePath"],
        "thumbnailPath": file_info["thumbnailPath"],
        "url": file_info["url"],
        "thumbnailUrl": file_info["thumbnailUrl"],
        "tags": tags,
        "remark": remark,
        "favorite": favorite,
        "originalName": file_info["originalName"],
    })


async def run_render_task(
    model_config_id: str,
    prompt: str,
    size: str,
    count: int,
    selected_asset_ids: list[str],
    line_art: UploadFile,
    style_reference: UploadFile | None,
    temp_assets: Iterable[UploadFile],
) -> dict:
    config = render_db.get_model_config(model_config_id, include_secret=True)
    if not config:
        raise HTTPException(status_code=404, detail="模型配置不存在")
    if not config.get("enabled"):
        raise HTTPException(status_code=400, detail="模型配置未启用")
    if not config.get("apiKey"):
        raise HTTPException(status_code=400, detail="模型配置缺少 API Key")
    line_info = await save_upload_info(line_art, "line_art", "temp")
    style_info = await save_upload_info(style_reference, "style_reference", "temp") if style_reference else None
    library_assets = []
    for asset_id in selected_asset_ids:
        asset = render_db.get_asset(asset_id)
        if asset:
            library_assets.append({
                **asset,
                "role": "asset",
                "assetId": asset["id"],
                "mimeType": _guess_mime(asset.get("filePath", "")),
                "originalName": asset.get("name", "asset"),
            })
    temp_infos = []
    for index, upload in enumerate(temp_assets or []):
        if upload and upload.filename:
            temp_infos.append(await save_upload_info(upload, "temp_asset", "temp", category=f"临时配件{index + 1}"))

    resolved_size = _resolve_render_size("quick", size)
    effective_prompt = _effective_prompt(prompt, "quick")
    task = render_db.create_task({
        "modelConfigId": model_config_id,
        "modelConfigSnapshot": _config_snapshot(config),
        "prompt": effective_prompt,
        "size": resolved_size,
        "count": OUTPUT_IMAGE_COUNT,
        "selectedAssetIds": selected_asset_ids,
        "files": [line_info] + ([style_info] if style_info else []) + temp_infos,
    })
    render_db.update_task(task["id"], {"status": "running", "startedAt": utc_now_iso()})
    provider_request = RenderProviderRequest(
        config=config,
        prompt=effective_prompt,
        size=resolved_size,
        count=OUTPUT_IMAGE_COUNT,
        line_art=line_info,
        style_reference=style_info,
        assets=library_assets,
        temp_assets=temp_infos,
    )
    try:
        response = get_provider(config.get("provider")).render(provider_request)
        images = _persist_results(task["id"], response.get("images", []))
        updated = render_db.update_task(task["id"], {
            "status": "completed",
            "images": images,
            "raw": _success_raw_summary(response.get("raw")),
            "finishedAt": utc_now_iso(),
        })
        return updated or task
    except ProviderError as exc:
        updated = render_db.update_task(task["id"], {
            "status": "failed",
            "errorType": exc.error_type,
            "errorMessage": exc.message,
            "upstreamRawError": exc.raw,
            "finishedAt": utc_now_iso(),
        })
        raise HTTPException(status_code=exc.status_code, detail={"task": updated, "errorType": exc.error_type, "message": exc.message, "raw": exc.raw}) from exc


async def create_render_task_request(
    model_config_id: str,
    prompt: str,
    size: str,
    count: int,
    selected_asset_ids: list[str],
    line_art: UploadFile | None,
    style_reference: UploadFile | None,
    temp_assets: Iterable[UploadFile],
    render_mode: str = "quick",
    source_type: str = "image",
    source_side: str = "front",
    source_task_id: str = "",
    reference_bindings: dict | None = None,
    reference_uploads: dict[str, Iterable[UploadFile]] | None = None,
    segmentation_id: str = "",
    source_dxf: UploadFile | None = None,
    chat: bool = False,
    parent_id: str = "",
    parent_index: int = -1,
    reference_order: list[str] | None = None,
    reference_uses: list[str] | None = None,
    edit_mask: UploadFile | None = None,
    thread_id: str = "",
    reference_regions: dict | None = None,
) -> tuple[dict, RenderProviderRequest]:
    config = render_db.get_model_config(model_config_id, include_secret=True)
    if not config:
        raise HTTPException(status_code=404, detail="模型配置不存在")
    if not config.get("enabled"):
        raise HTTPException(status_code=400, detail="模型配置未启用")
    if not config.get("apiKey"):
        raise HTTPException(status_code=400, detail="模型配置缺少 API Key")

    if chat and (render_mode != "quick" or config.get("apiType") == "openai_images_generations"):
        raise HTTPException(400, "对话渲染需要支持多图输入的图片编辑模型")
    if chat and (style_reference or temp_assets):
        raise HTTPException(400, "请按部件选择对话参考图")
    if chat and (count not in (1, 2) or not prompt.strip() or len(prompt) > 4000):
        raise HTTPException(400, "请输入 1 至 4000 字的要求，选择 1 或 2 张效果图")
    parent = render_db.get_task(parent_id) if chat and parent_id else None
    if parent_id and not parent:
        raise HTTPException(404, "上一版任务已不存在，请新建对话")
    previous = None
    if parent:
        if line_art or source_dxf:
            raise HTTPException(400, "更换结构线稿请新建对话")
        source_type, source_side = parent["sourceType"], parent["sourceSide"]
        source_task_id = parent.get("sourceTaskId", "")
        line_info = next((f for f in parent["files"] if f.get("role") == "line_art"), None)
        if not line_info or not os.path.isfile(line_info.get("filePath", "")):
            raise HTTPException(409, "原始线稿已失效，请重新上传")
        if parent_index >= 0:
            images = parent.get("images") or []
            if parent_index >= len(images) or not os.path.isfile(images[parent_index].get("filePath") or ""):
                raise HTTPException(409, "该版效果图未保存到本地，无法继续编辑，请从原线稿生成")
            path = images[parent_index]["filePath"]
            previous = {"role": "previous", "filePath": path, "mimeType": _guess_mime(path),
                        "originalName": "previous.png", "url": images[parent_index]["src"]}
    elif line_art:
        line_info = await save_upload_info(line_art, "line_art", "temp")
    else:
        raise HTTPException(400, "请先选择结构线稿")
    mask_info = None
    if edit_mask:
        if not chat or (parent and not previous):
            raise HTTPException(400, "请先选择要局部修改的图片版本")
        mask_info = await _save_edit_mask(edit_mask, (previous or line_info)["filePath"])
    style_info = await save_upload_info(style_reference, "style_reference", "temp") if style_reference else None
    dxf_info = next((f for f in parent["files"] if f.get("role") == "source_dxf"), None) if parent else None
    if source_dxf:
        dxf_content = await source_dxf.read()
        if not dxf_content:
            raise HTTPException(status_code=400, detail="DXF 文件为空")
        if len(dxf_content) > 40 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="DXF 文件不能超过40MB")
        saved_dxf = save_bytes(dxf_content, source_dxf.filename or "source.dxf", "temp")
        dxf_info = {**saved_dxf, "role": "source_dxf", "mimeType": "application/dxf"}

    normalized_bindings = _normalize_reference_bindings(reference_bindings, selected_asset_ids)
    bound_asset_roles = {
        asset_id: role
        for role, binding in normalized_bindings.items()
        for asset_id in binding["assetIds"]
    }
    library_assets = []
    all_asset_ids = list(dict.fromkeys(selected_asset_ids + list(bound_asset_roles)))
    for asset_id in all_asset_ids:
        asset = render_db.get_asset(asset_id)
        if chat and (not asset or not os.path.isfile(asset.get("filePath", ""))):
            raise HTTPException(409, "选中的素材已不可用，请移除后重选")
        if asset:
            target_role = bound_asset_roles.get(asset_id) or _role_for_category(asset.get("category", ""))
            library_assets.append({
                **asset,
                "role": "reference",
                "targetRole": target_role,
                "category": asset.get("category") if chat else _role_label(target_role),
                "assetId": asset["id"],
                "mimeType": _guess_mime(asset.get("filePath", "")),
                "originalName": asset.get("name", "asset"),
            })

    temp_infos = []
    for index, upload in enumerate(temp_assets or []):
        if upload and upload.filename:
            temp_infos.append(await save_upload_info(upload, "temp_asset", "temp", category=f"临时配件{index + 1}"))

    bound_upload_infos: list[dict] = []
    ordered_refs = {f"asset:{item['assetId']}": item for item in library_assets}
    if parent:
        # A client may reuse only references belonging to the selected turn, never arbitrary paths.
        available = {f["id"]: f for f in parent["files"] if f.get("id") and
                     f.get("role") in ("component_reference", "temp_asset", "style_reference")}
        for role, binding in normalized_bindings.items():
            spec = (reference_bindings or {}).get(role, {})
            ids = spec.get("reuseIds", []) if isinstance(spec, dict) else []
            if not isinstance(ids, list):
                raise HTTPException(400, "临时参考图列表无效")
            for file_id in ids:
                item = available.pop(str(file_id), None)
                if not item or not os.path.isfile(item.get("filePath", "")):
                    raise HTTPException(409, "上次的临时参考图已失效，请重新选择")
                info = {**item, "targetRole": role, "role": "component_reference", "category": _role_label(role)}
                binding["files"].append(info)
                bound_upload_infos.append(info)
                ordered_refs[f"stored:{file_id}"] = info
    for role, uploads in (reference_uploads or {}).items():
        if role not in normalized_bindings:
            continue
        for index, upload in enumerate(uploads or []):
            if not upload or not upload.filename:
                continue
            info = await save_upload_info(upload, "component_reference", "temp", category=_role_label(role))
            info["targetRole"] = role
            bound_upload_infos.append(info)
            normalized_bindings[role]["files"].append(info)
            ordered_refs[f"new:{role}:{index}"] = info

    if style_info:
        style_info["targetRole"] = "panel"
        style_info["category"] = _role_label("panel")
        normalized_bindings["panel"]["files"].append(style_info)
    for info in temp_infos:
        info["targetRole"] = "hardware"
        normalized_bindings["hardware"]["files"].append(info)

    segmentation = render_db.get_segmentation(segmentation_id) if segmentation_id else {}
    if render_mode == "precise" and source_type == "image" and (not segmentation or not segmentation.get("confirmed")):
        raise HTTPException(status_code=409, detail="普通图片精准模式需要先识别并确认部件区域")

    normalized_mode = render_mode if render_mode in {"quick", "precise"} else "quick"
    if chat and (size or "").lower() in {"", "original", "auto"}:
        size = "1k"
    resolved_size = _resolve_render_size(normalized_mode, size)
    effective_prompt = _effective_prompt(prompt, normalized_mode)
    if source_type in {"task", "dxf"}:
        effective_prompt += (
            "\n以结构线稿的可见轮廓为准。门套压住门框，门框压住门扇，"
            "被遮住的边不外露，不得把框扇搭接线做成额外套框、装饰条或双缝。保留实际门缝和五金位置。"
            "若分区内画有连续等距竖条，须从首条到末条铺满原分区，保留条数、间距和上下留边，"
            "表现为同材质的立体压纹，不能缩成几根边饰或改为平板。"
        )
    chat_info = None
    guide = None
    if chat:
        # Multipart groups uploads by role, while users refer to the displayed image numbers.
        if reference_order and (len(reference_order) != len(ordered_refs) or set(reference_order) != set(ordered_refs)):
            raise HTTPException(400, "参考图顺序已变化，请检查后重新提交")
        references = [ordered_refs[k] for k in reference_order] if reference_order else list(ordered_refs.values())
        if reference_uses and (
            not reference_order or len(reference_uses) != len(references)
            or any(use not in {"component", "texture", "color", "door-texture", "door-color", "locator", "auto", *DECOR_USES}
                   for use in reference_uses)
        ):
            raise HTTPException(400, "参考图用途与图片不匹配，请检查后重新提交")
        uses = {}
        if reference_regions and not set(reference_regions).issubset(reference_order or []):
            raise HTTPException(400, "参考图与定位范围不匹配，请重新框选")
        regions, markers = {}, {}
        prior_uses = ((parent or {}).get("chat") or {}).get("referenceUses") or {}
        chat_info = {"message": prompt.strip(), "parentId": parent_id, "imageIndex": parent_index,
                     "references": [r.get("assetId") or r["id"] for r in references],
                     "referenceUses": uses, "referenceRegions": regions,
                     "threadId": ((parent.get("chat") or {}).get("threadId") or parent_id) if parent else thread_id}
        labels = ["图1：结构线稿，门框覆盖门扇线条，保持门框、分区、比例与开向。"]
        if previous:
            labels.append("图2：用户选中的上一版效果。只修改本轮要求的部分，其他外观和构图保持不变。")
        has_design = False
        for i, ref in enumerate(references):
            # Keep the use attached to a stable asset/file id, not a picture number:
            # the previous result can occupy picture 2 on the next turn.
            key = ref.get("assetId") or ref["id"]
            default = {"颜色": "color", "纹理": "texture"}.get(ref.get("category"), "component")
            if default != "component" and ref["targetRole"] == "panel":
                default = "door-" + default
            use = reference_uses[i] if reference_uses else prior_uses.get(key, default)
            uses[key] = use
            has_design |= use in DECOR_USES or use in ("locator", "auto") or (
                use == "component" and ref["targetRole"] in {"panel", "frame", "trim"})
            if use in DECOR_USES and ref["targetRole"] not in {"panel", "frame", "trim", "glass"}:
                raise HTTPException(400, "装饰造型请选择门扇、门框、门套或玻璃")
            if ref["role"] == "component_reference" and use != "component":
                ref["category"] = REFERENCE_CATEGORIES[use]
            number = len(labels) + 1
            labels.append(_chat_reference_label(number, ref, use))
            if reference_regions and reference_order[i] in reference_regions:
                box = reference_regions[reference_order[i]]
                if (use not in {"auto", "component", *DECOR_USES} or not isinstance(box, list) or len(box) != 4
                        or not all(type(n) is int and 0 <= n <= 1000 for n in box)
                        or box[0] >= box[2] or box[1] >= box[3]):
                    raise HTTPException(400, "定位范围无效，请重新框选")
                regions[key] = markers[number] = box
                labels[-1] += (f" 仅限定位图编号{number}的框内，左上为原点，"
                               f"横向{box[0]/10:g}%至{box[2]/10:g}%，纵向{box[1]/10:g}%至{box[3]/10:g}%。")
        if markers:
            guide = _placement_guide(line_info, markers)
            labels.append(f"图{len(labels)+1}：图1的定位副本。框内数字对应参考图编号，优先于自动匹配。"
                          "框是最大范围，仍沿框内的定位圆或路径塑形；不得输出色框、编号或标记。")
        if has_design or any(word in prompt for word in ("定位圆", "盘龙", "花枝", "线条造型", "简图定位")):
            side = "背面" if source_side == "back" else "正面"
            effective_prompt += "\n" + side + "造型约束：" + DESIGN_RULES
        if mask_info:
            base_number = 2 if previous else 1
            if not previous:
                labels[0] = "图1：需要局部修改的原图，保留原图构图和全部未选中的细节。"
            labels.append(
                f"图{len(labels)+1}：图{base_number}的精确选区蒙版，白色为可编辑范围，黑色必须原样保留。"
                f"以图{base_number}为底图，仅修改白色区域内的指定内容。返回完整原构图，不缩放、不移动，不输出蒙版。"
            )
        effective_prompt = "\n".join(labels) + "\n本轮要求：" + effective_prompt
        if count == 2:
            effective_prompt += (
                "\n输出两个独立版本，每张只呈现一套完整门体，不做拼图或左右对比。"
                "要求不同风格时，在保留指定结构、颜色和配件的前提下，用材质处理与光影区分两版。"
            )
    output_count = count if chat else OUTPUT_IMAGE_COUNT
    task = render_db.create_task({
        "modelConfigId": model_config_id,
        "modelConfigSnapshot": _config_snapshot(config),
        "prompt": effective_prompt,
        "size": resolved_size,
        "chat": chat_info,
        "count": output_count,
        "selectedAssetIds": selected_asset_ids,
        "files": [line_info] + ([dxf_info] if dxf_info else []) + ([style_info] if style_info else []) + temp_infos + bound_upload_infos + ([guide] if guide else []) + ([mask_info] if mask_info else []),
        "renderMode": normalized_mode,
        "sourceType": source_type if source_type in {"task", "dxf", "image"} else "image",
        "sourceSide": source_side if source_side in {"front", "back"} else "front",
        "sourceTaskId": source_task_id,
        "referenceBindings": normalized_bindings,
        "segmentation": segmentation or {},
    })
    provider_request = RenderProviderRequest(
        config=config,
        prompt=effective_prompt,
        size=resolved_size,
        count=output_count,
        line_art=line_info,
        style_reference=previous or style_info,
        assets=references if chat else library_assets,
        temp_assets=([guide] if guide else []) if chat else bound_upload_infos + temp_infos,
        labeled_prompt=chat,
        edit_mask=mask_info,
    )
    return task, provider_request


DECOR_USES = {"disc": "圆盘造型", "ornament": "花件", "molding": "造型线条"}
REFERENCE_CATEGORIES = {**DECOR_USES, "locator": "定位图", "auto": "其他", "texture": "纹理",
                        "door-texture": "纹理", "color": "颜色", "door-color": "颜色"}
DESIGN_RULES = (
    "一次合成一套完整门体。图1和标注参数决定外形、扇数、开向、框套宽度、分格、缝隙与五金位置，"
    "不得照搬参考照片的门型、视角、尺寸或背景。已有明确细节和重复线条照图1保留。"
    "仅在用户指定或与参考图案明确对应的简画位置补造型：圆弧、外包框和引导线限定位置、范围与走向，"
    "不是额外的金属圈、线槽或边框。其余真实构件、圆形拉手和玻璃边界不作占位符。"
    "独立装饰图优先于对应部件款式图；只有整扇参考图时直接提取其中对应的图案。"
    "圆盘按图1圆心和直径等比内接，不超出圆周；对开门若两半圆隔中缝相对，合为一个连续图案，"
    "保留中缝，不复制两套。花枝随定位区舒展，造型线条沿原路径收口，不能横跨其他分区。"
    "不得在无依据处添加图案。后续只改本轮指定内容，局部编辑以选区为限。"
)


def _chat_reference_label(number: int, ref: dict, use: str) -> str:
    role = ref["targetRole"]
    name = ref.get("name") or ref["originalName"]
    part = {"panel": "门扇", "frame": "门框", "trim": "门套", "glass": "玻璃", "hardware": "五金"}[role]
    target = "整门金属面（门扇、门框和门套，不含五金和玻璃）" if use.startswith("door-") else part
    if use == "auto":
        return (f"图{number}：自动匹配「{name}」。按图中主体与图1的轮廓、位置和本轮要求，识别是门扇、门框、门套、"
                "圆盘、花枝、线条、五金还是表面样板，只取对应部分。整门照片优先提取门扇装饰；"
                "纯色或纹理样板只作用于整门金属面，不改变五金与玻璃。明确指定用途的图优先，不确定不添加。")
    if use == "locator":
        return (f"图{number}：装饰定位图。只取图中简画的圆、路径及手绘框所标的位置与大小，映射到图1。"
                "手绘框内数字对应素材发送序号（不含图1，包含定位图本身），不复制标记、文字、底色或门型。")
    if use in {"texture", "door-texture"}:
        return (f"图{number}：纹理「{name}」，仅将表面纹路、走向和质感应用于{target}。"
                "不取样板颜色、形状或款式，不改变原有分格、压纹和结构。")
    if use in {"color", "door-color"}:
        return f"图{number}：颜色「{name}」，仅将色调和明暗应用于{target}，不采用其纹理、款式或结构。"
    if use in DECOR_USES:
        detail = {
            "disc": "提取圆盘内的主体纹样、朝向、浮雕层次和镂空细节，填入对应定位圆，不能只做一个空圈",
            "ornament": "提取花件或花枝的主枝走向、分支、疏密、层次和连接方式，贴合对应轮廓",
            "molding": "提取装饰线的断面、线脚、转角和起伏，沿简画线的路径和端点成形",
        }[use]
        return (f"图{number}：{DECOR_USES[use]}「{name}」，仅用于图1的{part}。{detail}。"
                "只取造型，不替换底板、五金或其他部件，表面服从指定色板和纹理。")
    if role == "panel":
        return (f"图{number}：门扇款式「{name}」，只将门扇的造型和装饰细节用于图1的门扇。"
                "分格、尺寸和比例服从图1，不复制门框、五金或背景。颜色和纹理以专用样板为准。")
    category = ref.get("category")
    label = category if role == "hardware" and category in {"花件", "拉手", "合页", "锁具"} else part
    return f"图{number}：{label}「{name}」，只参考{label}的款式，保持图1的位置、比例和其他部件不变。"


def _placement_guide(line_info, markers):
    # Keep the original CAD clean. Supply a separate annotated copy to the
    # same model call, with the current turn's image numbers (including edits).
    try:
        with Image.open(line_info["filePath"]) as raw:
            if raw.width * raw.height > 25_000_000:
                raise HTTPException(413, "定位底图过大，请使用 2500 万像素以内的线稿")
            raw.draft("RGB", (1600, 1600))
            image = ImageOps.exif_transpose(raw).convert("RGBA")
        image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", image.size, "white")
        canvas.paste(image, mask=image.getchannel("A"))
        draw = ImageDraw.Draw(canvas)
        width = max(2, max(image.size) // 480)
        try:
            font = ImageFont.load_default(size=width * 7)
        except TypeError:  # Pillow 10.0
            font = ImageFont.load_default()
        for number, box in markers.items():
            x, y, right, bottom = [round(v * (image.size[i % 2] - 1) / 1000) for i, v in enumerate(box)]
            draw.rectangle((x, y, right, bottom), outline="#e32755", width=width)
            draw.text((x+width, y+width), str(number), fill="white", stroke_width=width,
                      stroke_fill="#e32755", font=font)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(400, "线稿无法生成定位图，请重新上传") from exc
    saved = save_bytes(_png(canvas), "placement.png", "temp")
    return {**saved, "id": saved["fileId"], "role": "placement", "mimeType": "image/png"}


def _normalize_reference_bindings(raw: dict | None, legacy_asset_ids: list[str]) -> dict:
    roles = ("panel", "trim", "frame", "glass", "hardware")
    bindings = {role: {"assetIds": [], "files": []} for role in roles}
    if isinstance(raw, dict):
        for role in roles:
            value = raw.get(role, {})
            ids = value.get("assetIds", []) if isinstance(value, dict) else value
            if isinstance(ids, list):
                bindings[role]["assetIds"] = list(dict.fromkeys(str(item) for item in ids if str(item)))
    assigned = {item for binding in bindings.values() for item in binding["assetIds"]}
    bindings["hardware"]["assetIds"].extend(item for item in legacy_asset_ids if item not in assigned)
    return bindings


def _role_for_category(category: str) -> str:
    category = canonical_asset_category(category)
    if category in {"门扇款式", "颜色", "纹理"}:
        return "panel"
    if category in {"门套款式", "门头"}:
        return "trim"
    if category == "门框":
        return "frame"
    if category == "玻璃":
        return "glass"
    return "hardware"


def _role_label(role: str) -> str:
    return {
        "panel": "门扇款式",
        "trim": "门套/门头门柱",
        "frame": "门框材质",
        "glass": "玻璃",
        "hardware": "五金配件",
    }.get(role, "其他")


def _png(image: Image.Image) -> bytes:
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


async def _save_edit_mask(upload: UploadFile, original: str) -> dict:
    data = await upload.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(413, "选区过大，请缩小图片后重试")
    try:
        with Image.open(BytesIO(data), formats=["PNG"]) as image, Image.open(original) as base:
            if (image.width * image.height > 20_000_000 or base.width * base.height > 20_000_000
                    or image.size != ImageOps.exif_transpose(base).size):
                raise HTTPException(400, "选区与原图尺寸不一致或图片过大，请重新选择")
            mask = image.convert("L")
            if not mask.getbbox():
                raise HTTPException(400, "选区为空，请重新涂选")
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(400, "无法读取选区或原图") from exc
    saved = save_bytes(_png(mask), "selection.png", "temp")
    return {**saved, "id": saved["fileId"], "role": "edit_mask", "mimeType": "image/png"}


def _apply_selection(data: bytes, request: RenderProviderRequest | None) -> bytes:
    if not request or not request.edit_mask:
        return data
    # Recompose in original pixel coordinates even for multi-image providers
    # that interpret the supplied mask only as visual guidance.
    source = request.style_reference or request.line_art
    with Image.open(source["filePath"]) as base, Image.open(request.edit_mask["filePath"]) as mask, \
            Image.open(BytesIO(data)) as output:
        original = ImageOps.exif_transpose(base).convert("RGBA")
        edited = ImageOps.exif_transpose(output).convert("RGBA").resize(original.size, Image.Resampling.LANCZOS)
        return _png(Image.composite(edited, original, mask))


def execute_render_task(task_id: str, provider_request: RenderProviderRequest) -> dict | None:
    render_db.update_task(task_id, {"status": "running", "startedAt": utc_now_iso()})
    try:
        response = get_provider(provider_request.config.get("provider")).render(provider_request)
        images = _persist_results(task_id, response.get("images", []), provider_request.count, provider_request)
        if not images:
            raise ProviderError("模型未返回效果图，请检查模型和参考图")
        return render_db.update_task(task_id, {
            "status": "completed",
            "images": images,
            "errorMessage": response.get("warning") or (
                f"模型仅返回 {len(images)} 张，已保留结果，未自动补发。" if len(images) < provider_request.count else ""
            ),
            "raw": _success_raw_summary(response.get("raw")),
            "finishedAt": utc_now_iso(),
        })
    except ProviderError as exc:
        return render_db.update_task(task_id, {
            "status": "failed",
            "errorType": exc.error_type,
            "errorMessage": exc.message,
            "upstreamRawError": exc.raw,
            "finishedAt": utc_now_iso(),
        })
    except Exception as exc:
        logger.exception("Render background task failed")
        return render_db.update_task(task_id, {
            "status": "failed",
            "errorType": "internal_error",
            "errorMessage": f"效果渲染服务内部错误: {type(exc).__name__}: {exc}",
            "finishedAt": utc_now_iso(),
        })


def execute_precise_render_task(task_id: str, provider_request: RenderProviderRequest) -> dict | None:
    task = render_db.get_task(task_id)
    if not task:
        return None
    render_db.update_task(task_id, {"status": "running", "startedAt": utc_now_iso()})
    try:
        references: dict[str, list[dict]] = {role: [] for role in ("panel", "trim", "frame", "glass", "hardware")}
        for item in provider_request.assets + provider_request.temp_assets:
            role = str(item.get("targetRole") or "hardware")
            references.setdefault(role, []).append(item)
        side = task.get("sourceSide", "front")
        if task.get("sourceType") in {"task", "dxf"}:
            from .layered_render import render_layered_dxf
            if task.get("sourceType") == "task" and task.get("sourceTaskId"):
                import main as main_module
                drawing_task = main_module.task_db.get_task(task["sourceTaskId"])
                if not drawing_task:
                    raise ValueError("关联的图纸任务不存在")
                dxf_bytes = main_module._render_cad_bytes(drawing_task.get("params") or {})
            else:
                dxf_info = next((item for item in task.get("files", []) if item.get("role") == "source_dxf"), None)
                if not dxf_info or not dxf_info.get("filePath"):
                    raise ValueError("上传的 DXF 文件不存在")
                with open(dxf_info["filePath"], "rb") as handle:
                    dxf_bytes = handle.read()
            result = render_layered_dxf(
                _decode_dxf(dxf_bytes),
                target_long_edge=_target_long_edge(task.get("size", "original")),
                ai_config=provider_request.config,
                reference_bindings=references,
                include_psd=False,
                selected_side=side,
            )
            final_bytes = result.get("selected_jpg")
            layer_pngs = result.get("selected_layer_pngs")
            if not final_bytes or not layer_pngs:
                raise ValueError(f"精准模式未生成有效的{side}单面图层")
            segmentation = {"source": "dxf", "confirmed": True, "confidence": 1.0}
        else:
            from .precise_render import render_precise_image

            segmentation = task.get("segmentation") or {}
            if not segmentation.get("confirmed"):
                raise ValueError("普通图片精准模式需要先完成区域识别与确认")
            line_info = next((item for item in task.get("files", []) if item.get("role") == "line_art"), None)
            if not line_info or not line_info.get("filePath"):
                raise ValueError("精准模式线稿文件不存在")
            result = render_precise_image(
                line_info["filePath"],
                segmentation.get("masks", {}),
                provider_request.config,
                references,
                target_long_edge=_target_long_edge(task.get("size", "4k")),
            )
            final_bytes = result["image_bytes"]
            layer_pngs = result["layer_pngs"]
        final_saved = save_bytes(final_bytes, f"{task_id}-{side}-precise.jpg", "results")
        final_image = {
            "id": f"{task_id}-1",
            "type": "file",
            "src": final_saved["url"],
            "filePath": final_saved["filePath"],
        }
        component_layers = {}
        for role, content in layer_pngs.items():
            saved = save_bytes(content, f"{task_id}-{role}.png", "results")
            component_layers[role] = {
                "currentVersion": 1,
                "versions": [{
                    "version": 1,
                    "url": saved["url"],
                    "filePath": saved["filePath"],
                    "originalName": saved["originalName"],
                }],
            }
        return render_db.update_task(task_id, {
            "status": "completed",
            "images": [final_image],
            "compositeImage": final_image,
            "componentLayers": component_layers,
            "segmentation": segmentation,
            "materialMode": result.get("material_mode", "flat"),
            "materialNote": result.get("material_note", ""),
            "geometryManifest": result.get("geometry_manifest"),
            "geometryValidation": result.get("geometry_validation"),
            "finishedAt": utc_now_iso(),
        })
    except DxfGeometryValidationError as exc:
        logger.warning("DXF geometry validation failed for render task %s", task_id)
        return render_db.update_task(task_id, {
            "status": "failed",
            "errorType": "dxf_geometry_validation",
            "errorMessage": f"DXF 结构检查未通过: {exc}",
            "geometryManifest": exc.geometry_manifest,
            "geometryValidation": exc.geometry_validation,
            "finishedAt": utc_now_iso(),
        })
    except Exception as exc:
        logger.exception("Precise render background task failed")
        return render_db.update_task(task_id, {
            "status": "failed",
            "errorType": "precise_render_error",
            "errorMessage": f"精准分区生成失败: {exc}",
            "finishedAt": utc_now_iso(),
        })


def execute_component_regeneration(task_id: str, role: str) -> dict | None:
    task = render_db.get_task(task_id)
    if not task:
        return None
    allowed = {"panel", "trim", "frame", "glass", "hardware"}
    if role not in allowed:
        return render_db.update_task(task_id, {"status": "failed", "errorMessage": "不支持的部件类型"})
    config = render_db.get_model_config(task.get("modelConfigId", ""), include_secret=True)
    if not config or not config.get("enabled") or not config.get("apiKey"):
        return render_db.update_task(task_id, {"status": "failed", "errorMessage": "当前渲染模型不可用"})
    render_db.update_task(task_id, {
        "status": "running",
        "errorType": "",
        "errorMessage": "",
        "upstreamRawError": "",
        "startedAt": utc_now_iso(),
    })
    try:
        references = _task_references(task)
        if not references.get(role):
            raise ValueError(f"{_role_label(role)}没有可用参考图")
        side = task.get("sourceSide", "front")
        single_binding = {name: (references.get(name, []) if name == role else []) for name in allowed}
        if task.get("sourceType") in {"task", "dxf"}:
            from .layered_render import render_layered_dxf
            if task.get("sourceType") == "task" and task.get("sourceTaskId"):
                import main as main_module
                drawing_task = main_module.task_db.get_task(task["sourceTaskId"])
                if not drawing_task:
                    raise ValueError("关联的图纸任务不存在")
                dxf_bytes = main_module._render_cad_bytes(drawing_task.get("params") or {})
            else:
                dxf_info = next((item for item in task.get("files", []) if item.get("role") == "source_dxf"), None)
                if not dxf_info or not dxf_info.get("filePath"):
                    raise ValueError("上传的 DXF 文件不存在")
                with open(dxf_info["filePath"], "rb") as handle:
                    dxf_bytes = handle.read()
            result = render_layered_dxf(
                _decode_dxf(dxf_bytes),
                target_long_edge=_target_long_edge(task.get("size", "original")),
                ai_config=config,
                reference_bindings=single_binding,
                include_psd=False,
                selected_side=side,
            )
            layer_pngs = result.get("selected_layer_pngs") or {}
        else:
            from .precise_render import render_precise_image

            line_info = next((item for item in task.get("files", []) if item.get("role") == "line_art"), None)
            segmentation = task.get("segmentation") or {}
            if not line_info or not segmentation.get("confirmed"):
                raise ValueError("精准任务缺少已确认的线稿区域")
            result = render_precise_image(
                line_info["filePath"],
                segmentation.get("masks", {}),
                config,
                single_binding,
                target_long_edge=_target_long_edge(task.get("size", "4k")),
            )
            layer_pngs = result["layer_pngs"]

        content = layer_pngs.get(role)
        if not content:
            raise ValueError(f"{_role_label(role)}图层生成失败")
        layers = copy.deepcopy(task.get("componentLayers") or {})
        role_data = layers.setdefault(role, {"currentVersion": 0, "versions": []})
        next_version = max([int(item.get("version", 0)) for item in role_data.get("versions", [])] + [0]) + 1
        saved = save_bytes(content, f"{task_id}-{role}-v{next_version}.png", "results")
        role_data.setdefault("versions", []).append({
            "version": next_version,
            "url": saved["url"],
            "filePath": saved["filePath"],
            "originalName": saved["originalName"],
        })
        role_data["currentVersion"] = next_version
        final_image = _compose_component_layers(task_id, layers)
        return render_db.update_task(task_id, {
            "status": "completed",
            "errorType": "",
            "errorMessage": "",
            "upstreamRawError": "",
            "componentLayers": layers,
            "images": [final_image],
            "compositeImage": final_image,
            "psdStatus": "not_requested",
            "psdFile": None,
            "finishedAt": utc_now_iso(),
        })
    except Exception as exc:
        logger.exception("Component regeneration failed")
        return render_db.update_task(task_id, {
            "status": "completed",
            "errorType": "component_regeneration_error",
            "errorMessage": f"{_role_label(role)}重新生成失败: {exc}",
            "finishedAt": utc_now_iso(),
        })


def generate_task_psd(task_id: str) -> dict:
    task = render_db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="渲染任务不存在")
    if task.get("renderMode") != "precise" or task.get("status") != "completed":
        raise HTTPException(status_code=409, detail={"code": "PRECISE_RENDER_REQUIRED", "message": "快速 AI 结果需要先转为精准分区生成，才能生成可靠的分层 PSD"})
    layers = task.get("componentLayers") or {}
    first = _current_layer_image(layers, "panel") or _current_layer_image(layers, "frame") or _current_layer_image(layers, "trim")
    if first is None:
        raise HTTPException(status_code=422, detail="当前精准任务没有可用部件图层")
    width, height = first.size
    source_info = next((item for item in task.get("files", []) if item.get("role") == "line_art"), None)
    if source_info and source_info.get("filePath") and os.path.exists(source_info["filePath"]):
        source = Image.open(source_info["filePath"]).convert("RGBA").resize((width, height), Image.Resampling.LANCZOS)
    else:
        source = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    transparent = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    background = Image.new("RGBA", (width, height), (255, 255, 255, 255))
    from .psd_writer import PsdNode, write_psd

    def layer_or_blank(role: str) -> Image.Image:
        image = _current_layer_image(layers, role)
        return image if image is not None else transparent.copy()

    nodes = [
        PsdNode("01_原始线稿", source, visible=False),
        PsdNode("02_门套与门头门柱", layer_or_blank("trim")),
        PsdNode("03_门框", layer_or_blank("frame")),
        PsdNode("04_门扇", layer_or_blank("panel")),
        PsdNode("05_玻璃", layer_or_blank("glass")),
        PsdNode("06_拉手与锁具", layer_or_blank("hardware")),
        PsdNode("07_其他五金", transparent.copy()),
        PsdNode("08_阴影与高光", layer_or_blank("lighting")),
        PsdNode("09_背景", background),
    ]
    render_db.update_task(task_id, {"psdStatus": "generating"})
    try:
        content = write_psd(nodes, (width, height), dpi=300, compression=Compression.ZIP)
        saved = save_bytes(content, f"{task_id}-分层效果图.psd", "results")
        psd_file = {"url": saved["url"], "filePath": saved["filePath"], "originalName": saved["originalName"]}
        return render_db.update_task(task_id, {"psdStatus": "completed", "psdFile": psd_file}) or task
    except Exception as exc:
        render_db.update_task(task_id, {"psdStatus": "failed", "errorMessage": f"PSD 生成失败: {exc}"})
        raise HTTPException(status_code=422, detail=f"PSD 生成失败: {exc}") from exc


def _current_layer_image(layers: dict, role: str) -> Image.Image | None:
    role_data = layers.get(role) or {}
    version = role_data.get("currentVersion")
    current = next((item for item in role_data.get("versions", []) if item.get("version") == version), None)
    if not current or not current.get("filePath") or not os.path.exists(current["filePath"]):
        return None
    return Image.open(current["filePath"]).convert("RGBA")


def _task_references(task: dict) -> dict[str, list[dict]]:
    result: dict[str, list[dict]] = {role: [] for role in ("panel", "trim", "frame", "glass", "hardware")}
    for role, binding in (task.get("referenceBindings") or {}).items():
        if role not in result or not isinstance(binding, dict):
            continue
        for asset_id in binding.get("assetIds", []):
            asset = render_db.get_asset(str(asset_id))
            if asset:
                result[role].append({
                    **asset,
                    "role": "reference",
                    "targetRole": role,
                    "category": _role_label(role),
                    "assetId": asset["id"],
                    "mimeType": _guess_mime(asset.get("filePath", "")),
                    "originalName": asset.get("name", "asset"),
                })
        for item in binding.get("files", []):
            if isinstance(item, dict) and item.get("filePath"):
                result[role].append(item)
    return result


def _compose_component_layers(task_id: str, layers: dict) -> dict:
    ordered = ("seam", "trim", "frame", "panel", "glass", "hardware", "lighting")
    images: list[tuple[str, Image.Image]] = []
    for role in ordered:
        role_data = layers.get(role) or {}
        version = role_data.get("currentVersion")
        current = next((item for item in role_data.get("versions", []) if item.get("version") == version), None)
        if current and current.get("filePath") and os.path.exists(current["filePath"]):
            images.append((role, Image.open(current["filePath"]).convert("RGBA")))
    if not images:
        raise ValueError("没有可合成的部件图层")
    width, height = images[0][1].size
    canvas = Image.new("RGBA", (width, height), (255, 255, 255, 255))
    for role, image in images:
        if image.size != (width, height):
            raise ValueError(f"{role} 图层尺寸 {image.width}x{image.height} 与共享画布 {width}x{height} 不一致")
        canvas.alpha_composite(image)
    output = encode_jpeg(np.array(canvas, dtype=np.uint8), quality=95)
    saved = save_bytes(output, f"{task_id}-composite.jpg", "results")
    return {"id": f"{task_id}-1", "type": "file", "src": saved["url"], "filePath": saved["filePath"]}


def _target_long_edge(size: str) -> int:
    value = str(size or "original").lower()
    if value == "4k":
        return 4096
    if value == "2k":
        return 2048
    if "x" in value:
        try:
            return max(int(part) for part in value.split("x", 1))
        except ValueError:
            pass
    return 1600


def _decode_dxf(content: bytes) -> str:
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("gb18030", errors="ignore")


def _persist_results(task_id: str, images: list[dict], count: int = OUTPUT_IMAGE_COUNT,
                     request: RenderProviderRequest | None = None) -> list[dict]:
    results = []
    for index, image in enumerate((images or [])[:count]):
        image_type = image.get("type")
        src = image.get("src", "")
        file_path = ""
        if image_type == "b64_json" and src:
            raw = src.split(",", 1)[1] if "," in src else src
            saved = save_bytes(_apply_selection(base64.b64decode(raw), request), f"{task_id}_{index + 1}.png", "results")
            src = saved["url"]
            file_path = saved["filePath"]
            image_type = "file"
        elif image_type == "url" and src:
            saved = _try_save_remote_image(src, task_id, index, request)
            if saved:
                src = saved["url"]
                file_path = saved["filePath"]
                image_type = "file"
        if request and request.edit_mask and not file_path:
            raise ProviderError("无法读取局部修改结果，原图未变动")
        results.append({"id": f"{task_id}-{index + 1}", "type": image_type or "url", "src": src, "filePath": file_path})
        if image.get("caption"):
            results[-1]["caption"] = image["caption"]
    return results


def file_response_path(path: str) -> str:
    full_path = os.path.abspath(os.path.join(RENDER_FILES_DIR, path))
    root = os.path.abspath(RENDER_FILES_DIR)
    try:
        inside_root = os.path.commonpath([root, full_path]) == root
    except ValueError:
        inside_root = False
    if not inside_root or not os.path.isfile(full_path):
        raise HTTPException(status_code=404, detail="文件不存在")
    return full_path


def _try_save_remote_image(url: str, task_id: str, index: int, edit: RenderProviderRequest | None = None) -> dict | None:
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "DoorERP-Render/1.0"})
        with urllib.request.urlopen(request, timeout=60) as response:
            content_type = response.headers.get("content-type", "")
            if not content_type.startswith("image/"):
                return None
            data = response.read()
        if edit and edit.edit_mask:
            return save_bytes(_apply_selection(data, edit), f"{task_id}_{index + 1}.png", "results")
        ext = ".jpg" if "jpeg" in content_type or "jpg" in content_type else ".png"
        return save_bytes(data, f"{task_id}_{index + 1}{ext}", "results")
    except Exception:
        return None


def _guess_mime(path: str) -> str:
    ext = os.path.splitext(path or "")[1].lower()
    if ext in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if ext == ".webp":
        return "image/webp"
    return "image/png"


def _clamp_count(count: int) -> int:
    return OUTPUT_IMAGE_COUNT


def _config_snapshot(config: dict) -> dict:
    return {
        "name": config.get("name", ""),
        "provider": config.get("provider", ""),
        "baseUrl": config.get("baseUrl", ""),
        "model": config.get("model", ""),
        "responseModel": config.get("responseModel", ""),
        "endpoint": config.get("endpoint", ""),
        "apiType": config.get("apiType", ""),
    }


def _success_raw_summary(raw) -> dict:
    if isinstance(raw, dict):
        return {"omitted": True, "keys": list(raw.keys())[:20]}
    if isinstance(raw, list):
        return {"omitted": True, "items": len(raw)}
    return {"omitted": True}
