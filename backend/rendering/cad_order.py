"""Composite saved renders into the matching views of a copy of the CAD print."""
import io
import math
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .cad_line_art import door_bounds
from .cad_sheet_jpg import _fit_plot_window


def _trim_background(path: Path) -> Image.Image:
    with Image.open(path) as source:
        source.thumbnail((4096, 4096))
        if "A" in source.getbands() or "transparency" in source.info:
            rgba = source.convert("RGBA")
            image = Image.new("RGB", source.size, "white")
            image.paste(rgba, mask=rgba.getchannel("A"))
        else:
            image = source.convert("RGB")

    # The prompt requests a white product background. Ignore isolated specks
    # and JPEG noise; never guess the scale from the provider's canvas size.
    sample = image.copy()
    sample.thumbnail((1024, 1024))
    mask = (np.asarray(sample).min(axis=2) < 241).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    if len(stats) < 2:
        raise ValueError("未识别到门体")
    x, y, w, h, _ = max(stats[1:], key=lambda row: row[cv2.CC_STAT_AREA])
    if w < sample.width * 0.15 or h < sample.height * 0.15:
        raise ValueError("门体范围不足")
    sx, sy = image.width / sample.width, image.height / sample.height
    return image.crop((round(x * sx), round(y * sy), round((x + w) * sx), round((y + h) * sy)))


def compose_order(dxf_text: str, sheet: dict, images: dict[str, Path]) -> bytes:
    bounds = door_bounds(dxf_text)
    with Image.open(io.BytesIO(sheet["content"])) as page:
        left, right, bottom, top = _fit_plot_window(sheet["cadBBox"], page.size)
        sx, sy = page.width / (right - left), page.height / (top - bottom)
        if bounds["front"][1] >= bounds["back"][0]:
            raise ValueError("正反面门体范围重叠")
        for side, path in images.items():
            x0, x1, y0, y1 = bounds[side]
            # CAD has Y up. Include the outer stroke, but not the dimension lines.
            x = math.floor((x0 - left) * sx) - 1
            y = math.floor((top - y1) * sy) - 1
            end_x = math.ceil((x1 - left) * sx) + 2
            end_y = math.ceil((top - y0) * sy) + 2
            if not (0 <= x < end_x <= page.width and 0 <= y < end_y <= page.height):
                raise ValueError("门体超出图框")
            door = _trim_background(path)
            size = end_x - x, end_y - y
            page.paste(door.resize(size, Image.Resampling.LANCZOS), (x, y))

        for quality in (96, 90, 82):
            buf = io.BytesIO()
            page.save(buf, "JPEG", quality=quality, subsampling=0)
            if buf.tell() <= 10 * 1024 * 1024:
                return buf.getvalue()
    raise ValueError("图片超出微信大小限制")
