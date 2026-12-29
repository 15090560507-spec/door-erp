"""Shared workshop annotations for CAD and Weixin order review."""
from models import CADRequest

SIMPLE_PRODUCT_NAMES = {"牌匾", "铝艺栅栏", "雨棚", "其他"}
LENGTH_PRODUCT_NAMES = {"牌匾", "雨棚", "其他"}


def overlaps(req):
    overlap_front = req.overlap_front if req.overlap_front is not None else req.overlap
    overlap_back = req.overlap_back if req.overlap_back is not None else req.overlap
    overlap_front_lr = req.overlap_front_lr if req.overlap_front_lr is not None else overlap_front
    overlap_front_top = req.overlap_front_top if req.overlap_front_top is not None else overlap_front
    overlap_back_lr = req.overlap_back_lr if req.overlap_back_lr is not None else overlap_back
    overlap_back_top = req.overlap_back_top if req.overlap_back_top is not None else overlap_back
    return overlap_front, overlap_back, overlap_front_lr, overlap_front_top, overlap_back_lr, overlap_back_top


def automatic_notes(req: CADRequest):
    product_name = (req.product_name or "").strip()
    is_simple_product = product_name in SIMPLE_PRODUCT_NAMES
    _, _, overlap_front_lr, overlap_front_top, overlap_back_lr, overlap_back_top = overlaps(req)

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
    return list(dict.fromkeys(frame_notes))


def combined_notes(req):
    existing = {line.strip() for line in req.sm.splitlines()}
    return "\n".join(line for line in [req.sm, *(n for n in automatic_notes(req) if n not in existing)] if line.strip())
