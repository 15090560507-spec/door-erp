import io

import cv2
import ezdxf
import numpy as np

from rendering.cad_sheet_jpg import render_dxf_sheet_jpg


def _dxf_text(include_order_form: bool = True) -> str:
    doc = ezdxf.new("R2013", setup=True)
    msp = doc.modelspace()
    if include_order_form:
        block = doc.blocks.new("ORDER_FORM")
        block.add_lwpolyline(
            [(0, 0), (2000, 0), (2000, 3000), (0, 3000)],
            close=True,
        )
        block.add_line((0, 300), (2000, 300))
        block.add_attdef("CUSTOMER", insert=(250, 150), height=80)
        order_form = msp.add_blockref("ORDER_FORM", (100, 50))
        order_form.add_auto_attribs({"CUSTOMER": "测试客户"})
    msp.add_lwpolyline(
        [(400, 500), (1000, 500), (1000, 2300), (400, 2300)],
        close=True,
        dxfattribs={"layer": "A-DOOR-FRAME"},
    )
    msp.add_text("正面", height=40, dxfattribs={"insert": (650, 2400)})
    msp.add_line((5000, 5000), (7000, 7000))
    stream = io.StringIO()
    doc.write(stream)
    return stream.getvalue()


def test_sheet_jpg_uses_order_form_outer_frame():
    result = render_dxf_sheet_jpg(_dxf_text(), output_size=(1188, 840))

    assert result["usedOrderForm"] is True
    assert result["cadBBox"] == [100.0, 2100.0, 50.0, 3050.0]
    image = cv2.imdecode(np.frombuffer(result["content"], dtype=np.uint8), cv2.IMREAD_COLOR)
    assert image is not None
    assert (image.shape[1], image.shape[0]) == (1188, 840)
    assert result["plotProfile"].startswith("autocad-monochrome")
    non_white = np.any(image < 245, axis=2)
    colored = (np.max(image, axis=2) - np.min(image, axis=2) > 8) & non_white
    assert np.count_nonzero(non_white) > 100
    assert np.count_nonzero(colored) < np.count_nonzero(non_white) * 0.01


def test_sheet_jpg_renders_order_form_attribute_values():
    doc = ezdxf.read(io.StringIO(_dxf_text()))
    insert = next(iter(doc.modelspace().query('INSERT[name=="ORDER_FORM"]')))
    primitives = []
    from cad_preview import _collect_entity

    _collect_entity(insert, primitives)

    assert any(
        primitive.kind == "text" and primitive.data.get("text") == "测试客户"
        for primitive in primitives
    )


def test_sheet_jpg_requires_order_form():
    import pytest

    with pytest.raises(ValueError, match="ORDER_FORM"):
        render_dxf_sheet_jpg(_dxf_text(False), output_size=(1188, 840))


def _square_sheet(draw):
    doc = ezdxf.new("R2013", setup=True)
    block = doc.blocks.new("ORDER_FORM")
    block.add_lwpolyline([(0, 0), (1000, 0), (1000, 1000), (0, 1000)], close=True)
    msp = doc.modelspace()
    msp.add_blockref("ORDER_FORM", (0, 0))
    draw(msp)
    stream = io.StringIO()
    doc.write(stream)
    jpg = render_dxf_sheet_jpg(stream.getvalue(), output_size=(600, 600))["content"]
    return cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_GRAYSCALE)


def test_sheet_wipeout_masks_door_but_keeps_handle_detail():
    def draw(msp):
        msp.add_line((100, 500), (900, 500))
        msp.add_wipeout([(300, 200), (700, 200), (700, 800), (300, 800)])
        msp.add_line((500, 250), (500, 750))

    image = _square_sheet(draw)
    assert image[296:304, 100:150].min() < 80  # door outside mask
    assert image[250:350, 200:275].min() > 240  # paper-white mask
    assert image[250:350, 296:304].min() < 80  # handle above mask


def test_sheet_cjk_strokes_do_not_fill_enclosed_spaces():
    image = _square_sheet(lambda msp: msp.add_text("图", height=500, dxfattribs={"insert": (50, 230)}))
    ink = (image[10:-10, 10:-10] < 128).astype(np.uint8)
    # A solid blot in the upper left of 图 spans nearly half the glyph width.
    _, _, width, _ = cv2.boundingRect(ink)
    assert width > 0
    assert cv2.distanceTransform(ink, cv2.DIST_L2, 5).max() < width * 0.12


def test_sheet_chinese_labels_are_not_repeated_missing_glyphs():
    # An empty .notdef rectangle passes the stroke-thickness check above.
    def sample(char):
        def draw(msp):
            style = msp.doc.styles.new("工程字")
            style.set_extended_font_data("SimSun")
            msp.add_text(char, height=155, dxfattribs={"insert": (300, 730)})
            msp.add_mtext(r"{\fSimSun|b1|i0|c134|p2;" + char + "}", dxfattribs={
                "style": "工程字", "insert": (300, 610), "char_height": 155,
            })
            insert = next(iter(msp.query("INSERT")))
            insert.add_attrib("CUSTOMER", char, (300, 65), dxfattribs={
                "style": "工程字", "height": 155,
            })
        return _square_sheet(draw) < 128

    first, second = sample("门"), sample("图")
    for row, kind in enumerate(("TEXT", "MTEXT", "ATTRIB")):
        region = np.s_[row * 200 + 6:(row + 1) * 200 - 6, 100:500]
        a, b = first[region], second[region]
        assert min(a.sum(), b.sum()) > 100, f"{kind}: Chinese label missing"
        assert (a ^ b).sum() > 0.25 * (a | b).sum(), f"{kind}: repeated missing glyph"
