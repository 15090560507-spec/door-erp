"""Plot the generated DXF order sheet to a fixed-size monochrome JPEG."""

from __future__ import annotations

import io
import os
import re
import tempfile
from typing import Iterable, Optional

import ezdxf
from ezdxf.addons.drawing import Frontend, RenderContext
from ezdxf.fonts import fonts
from ezdxf.addons.drawing.config import (
    BackgroundPolicy,
    ColorPolicy,
    Configuration,
    LinePolicy,
    LineweightPolicy,
)

from cad_preview import Primitive, _bbox, _collect_entity


ORDER_FORM_NAMES = {"ORDERFORM", "ORDER_FORM"}
DEFAULT_OUTPUT_SIZE = (5940, 4200)
DEFAULT_DPI = 100
PLOT_CONFIG_VERSION = "autocad-monochrome-5940x4200-v4"
FONT_FILES = (
    "simsun.ttc", "msyh.ttc", "uming.ttc",
    "NotoSerifCJKsc-Regular.otf", "NotoSansCJKsc-Regular.otf",
    "NotoSerifCJK-Regular.ttc", "NotoSansCJK-Regular.ttc",
)


def render_dxf_sheet_jpg(
    dxf_text: str,
    output_size: tuple[int, int] = DEFAULT_OUTPUT_SIZE,
) -> dict:
    """Render the ORDER_FORM window with AutoCAD-like monochrome plot rules."""
    doc = ezdxf.read(io.StringIO(dxf_text))
    crop_bbox = _order_form_bbox(doc)
    if crop_bbox is None:
        raise ValueError("DXF 中未找到 ORDER_FORM 图框，无法按打印窗口导出 JPG")

    content = _plot(doc, crop_bbox, output_size)
    width, height = output_size
    return {
        "content": content,
        "width": width,
        "height": height,
        "usedOrderForm": True,
        "cadBBox": [float(value) for value in crop_bbox],
        "plotProfile": PLOT_CONFIG_VERSION,
    }


def _order_form_bbox(doc) -> Optional[tuple[float, float, float, float]]:
    candidates: list[tuple[float, float, float, float]] = []
    for entity in doc.modelspace().query("INSERT"):
        name = str(getattr(entity.dxf, "name", "") or "").upper().replace(" ", "")
        if name not in ORDER_FORM_NAMES:
            continue
        primitives: list[Primitive] = []
        _collect_entity(entity, primitives)
        geometry = [item for item in primitives if item.kind != "text" and item.points]
        bbox = _primitive_bbox(geometry)
        if bbox:
            candidates.append(bbox)
    if not candidates:
        return None
    return max(candidates, key=_bbox_area)


def _primitive_bbox(primitives: Iterable[Primitive]) -> Optional[tuple[float, float, float, float]]:
    points = [point for primitive in primitives for point in primitive.points]
    return _bbox(points) if points else None


def _bbox_area(bbox: tuple[float, float, float, float]) -> float:
    min_x, max_x, min_y, max_y = bbox
    return max(max_x - min_x, 0) * max(max_y - min_y, 0)


def _fit_plot_window(
    bbox: tuple[float, float, float, float],
    output_size: tuple[int, int],
    margin_ratio: float = 0.0008,
) -> tuple[float, float, float, float]:
    """Expand the CAD window to the page aspect ratio without stretching it."""
    min_x, max_x, min_y, max_y = bbox
    width = max(max_x - min_x, 1.0)
    height = max(max_y - min_y, 1.0)
    center_x = (min_x + max_x) / 2
    center_y = (min_y + max_y) / 2
    width *= 1 + margin_ratio * 2
    height *= 1 + margin_ratio * 2
    page_ratio = output_size[0] / output_size[1]
    if width / height < page_ratio:
        width = height * page_ratio
    else:
        height = width / page_ratio
    return (
        center_x - width / 2,
        center_x + width / 2,
        center_y - height / 2,
        center_y + height / 2,
    )


def _plot(
    doc,
    crop_bbox: tuple[float, float, float, float],
    output_size: tuple[int, int],
) -> bytes:
    try:
        matplotlib_config = os.path.join(tempfile.gettempdir(), "door-erp-matplotlib")
        os.makedirs(matplotlib_config, exist_ok=True)
        os.environ.setdefault("MPLCONFIGDIR", matplotlib_config)
        import matplotlib

        matplotlib.use("Agg")
        from matplotlib import pyplot as plt
        from matplotlib.patches import PathPatch
        from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
        from ezdxf.npshapes import to_matplotlib_path
    except ImportError as exc:
        raise RuntimeError("CAD 打印后端未安装，请安装 matplotlib") from exc

    class SheetBackend(MatplotlibBackend):
        def draw_filled_polygon(self, points, properties):
            # Monochrome applies to ink, not WIPEOUT masks between the door and hardware.
            if self.current_entity is not None and self.current_entity.dxftype() == "WIPEOUT":
                properties = properties._replace(color="#ffffff")
            super().draw_filled_polygon(points, properties)

        def draw_filled_paths(self, paths, properties):
            # Font contours already encode holes. Hatch-style nesting can invert CJK strokes.
            if self.current_entity is None or self.current_entity.dxftype() not in {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}:
                return super().draw_filled_paths(paths, properties)
            if paths:
                self.ax.add_patch(PathPatch(
                    to_matplotlib_path(paths, detect_holes=False),
                    facecolor=properties.color, edgecolor="none", zorder=self._get_z(),
                ))

    _configure_cad_fonts(doc)
    width_px, height_px = output_size
    figure = plt.figure(
        figsize=(width_px / DEFAULT_DPI, height_px / DEFAULT_DPI),
        dpi=DEFAULT_DPI,
        facecolor="white",
    )
    axes = figure.add_axes((0, 0, 1, 1), facecolor="white")
    axes.set_axis_off()
    axes.set_aspect("auto")

    context = RenderContext(doc)
    backend = SheetBackend(axes, adjust_figure=False)
    config = Configuration(
        color_policy=ColorPolicy.BLACK,
        background_policy=BackgroundPolicy.WHITE,
        line_policy=LinePolicy.ACCURATE,
        lineweight_policy=LineweightPolicy.ABSOLUTE,
        # Matplotlib strokes are in points. Keep fine lines legible after phone downsampling.
        lineweight_scaling=72 / 25.4,
        min_lineweight=2 * 72 / DEFAULT_DPI,
        max_flattening_distance=0.1,
    )
    try:
        Frontend(context, backend, config=config).draw_layout(doc.modelspace(), finalize=True)
        left, right, bottom, top = _fit_plot_window(crop_bbox, output_size)
        axes.set_xlim(left, right)
        axes.set_ylim(bottom, top)
        output = io.BytesIO()
        figure.savefig(
            output,
            format="jpeg",
            dpi=DEFAULT_DPI,
            facecolor="white",
            edgecolor="white",
            pil_kwargs={"quality": 96, "subsampling": 0, "optimize": True},
        )
        return output.getvalue()
    finally:
        plt.close(figure)


def _configure_cad_fonts(doc) -> None:
    # ezdxf converts text to outlines before Matplotlib sees it. Its font
    # registry can silently return a Latin fallback for an unknown family.
    for filename in FONT_FILES:
        if not fonts.font_manager.has_font(filename):
            continue
        cmap = fonts.font_manager.get_ttf_font(filename).getBestCmap() or {}
        if all(ord(c) in cmap for c in "浙江西州将军铜门订货单图纸樘"):
            break
    else:
        raise RuntimeError("CAD 打印缺少可用中文字体，请安装 fonts-arphic-uming 或 fonts-noto-cjk")

    face = fonts.find_font_face(filename)
    for style in doc.styles:
        family, _, _ = style.get_extended_font_data()
        if style.dxf.name == "Standard" or family in {"", "SimSun", "宋体"}:
            style.dxf.font = face.filename

    # Inline font runs override the style, including inside the ORDER_FORM block.
    for entity in doc.entitydb.values():
        kind = entity.dxftype()
        if kind == "MTEXT":
            entity.text = re.sub(
                r"(\\[fF])(?:SimSun|宋体)(?=[|;])", lambda m: m[1] + face.family, entity.text
            )
        # UMing's smaller Latin cap height inflates CJK glyphs at the same DXF
        # height. Leave clearance for the sheet's fixed checkbox positions.
        if filename == "uming.ttc":
            if kind == "MTEXT":
                entity.dxf.char_height *= 0.80
            elif kind in {"TEXT", "ATTRIB", "ATTDEF"}:
                entity.dxf.height *= 0.88
