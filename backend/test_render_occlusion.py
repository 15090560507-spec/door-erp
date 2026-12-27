"""Keep complete production geometry, but send only visible edges to rendering."""

from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from PIL import Image

import main
from rendering import layered_render, storage
from rendering.cad_line_art import side_line_art_png


def _single_door(opening):
    return dict(
        dhdw="测试", ys="3号色", zmks="竖条", fmks="平板", mshd=80,
        sel_hys="可拆卸合页", st_val="标准锁体", fingerprint_lock="无",
        zmls="标配", fmls="标配", door_type="单门", dw=870, dh=2120,
        sel_kx="右开", sel_nk=opening, has_outer=False, has_inner=False,
        fw_left_str="48/62", fw_right_str="48/62", fw_top_str="48/62", th_str="48/62",
        door_panel_style="三列式布局", panel_three_col_a=150, panel_three_col_b=0,
        panel_three_col_c=65, panel_fill_b="竖条", enable_occlusion=False,
    )


def _runs(row):
    indices = np.flatnonzero(row)
    return [group.mean() for group in np.split(indices, np.flatnonzero(np.diff(indices) > 1) + 1) if group.size]


def _edges(png, geometry):
    image = np.asarray(Image.open(BytesIO(png)).convert("L"))
    scale = image.shape[0] / geometry["cadHeight"]
    margin = (geometry["cadWidth"] - 870) / 2
    return np.array(_runs(image[image.shape[0] // 3] < 130)) / scale - margin


@pytest.mark.parametrize("opening,covered", [("内开", "front"), ("外开", "back")])
def test_web_and_weixin_hide_only_covered_edges(tmp_path, monkeypatch, opening, covered):
    params = _single_door(opening)
    monkeypatch.setattr(main.task_db, "get_task", lambda _: {"params": params})
    monkeypatch.setattr(storage, "TEMP_DIR", str(tmp_path))
    monkeypatch.setattr(storage, "THUMB_DIR", str(tmp_path))
    views = main.get_task_line_art("test", {})["extraction"]
    for side in ("front", "back"):
        png = main._weixin_side(params, side)
        assert png == Path(views[side]["filePath"]).read_bytes()
        edges = _edges(png, views[side]["geometry"])
        if side == covered:
            assert edges[[0, 1, -2, -1]] == pytest.approx([0, 62, 808, 870], abs=1)
        else:
            # The 48 mm frame on the opposite face leaves the 50 mm leaf edge visible.
            assert np.any(abs(edges - 48) < 1)
            assert np.any(abs(edges - 50) < 1)
        if side == "front":
            stripes = edges[(edges > 203) & (edges < 752)]
            assert len(stripes) == 20
            assert stripes[[0, -1]] == pytest.approx([207, 749], abs=1)

    assert params["enable_occlusion"] is False
    original = main._cached_cad(main.CADRequest(**params))[1].decode()
    uncut = _edges(side_line_art_png(original, covered), views[covered]["geometry"])
    assert uncut[[1, 2, -3, -2]] == pytest.approx([50, 62, 808, 820], abs=1)


def test_layered_guide_and_exported_parts_follow_frame_overlap(monkeypatch):
    source = main._render_cad_bytes(_single_door("内开")).decode()
    material = Mock(side_effect=lambda rgb, *_: np.full_like(rgb, 150))
    monkeypatch.setattr(layered_render, "_apply_ai_material", material)
    result = layered_render.render_layered_dxf(
        source, target_long_edge=1200, selected_side="front", include_psd=False,
        ai_config={"provider": "fake"},
    )
    guide, _, _, prompt = material.call_args.args
    assert "等距竖线" in prompt
    roles = result["geometry_manifest"]["roles"]
    assert roles["panel"]["cad_bbox"] == pytest.approx([-385, 385, 53, 2069])
    left, _, right, _ = roles["frame"]["pixel_bbox"]
    scale = (right - left) / 870
    y = guide.shape[0] // 3
    x = lambda mm: round(left + scale * mm)
    red = guide[y, x(203):x(752), 0]
    assert len(_runs(red < np.median(red) - 10)) == 20
    layers = result["selected_layer_pngs"]
    panel = np.asarray(Image.open(BytesIO(layers["panel"])))
    frame = np.asarray(Image.open(BytesIO(layers["frame"])))
    for hidden, visible in [(56, 80), (814, 790)]:
        assert panel[y, x(hidden), 3] == 0
        assert frame[y, x(hidden), 3] == 255
        assert panel[y, x(visible), 3] == 255
        assert frame[y, x(visible), 3] == 0
    # Stripe guides belong to the model input, not black ink on the finished material.
    assert np.all(panel[y, x(203):x(752), :3] == 150)
