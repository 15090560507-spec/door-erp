"""Check actual downloadable sections and both elevations, not just form labels."""
import io
import json
import sqlite3

import ezdxf
import pytest
from fastapi import HTTPException

import main
from audit_cad_options import audit
from drawing import EzdxfDrawer
from models import CADRequest, normalized_drawing_options
from weixin_intake import review


def order(**changes):
    fields = dict(product_name="不锈钢镀铜门", door_type="对开门", dw=1800, dh=2400,
                  sel_kx="右开", sel_nk="外开", mshd=90, ys="2号色", st_val="霸王锁体",
                  has_outer=True, trim_front_in=160, overlap_front_lr=20, overlap_front_top=20,
                  has_inner=True, trim_back_in=120, overlap_back_lr=20, overlap_back_top=20,
                  zmls="标配", fmls="标配")
    return CADRequest(**{**fields, **changes})


# Alias, canonical name, section, elevation distances from outside for 160 and 120.
STYLES = [
    ("工字形", "工字形包套", "GZXBT", [30, 130], [30, 90]),
    ("平门套", "平包套", "PBT", [], []),
    ("阶梯", "阶梯包套", "JTBT", [80], [60]),
    ("斜", "斜包套", "XBT", [80], [60]),
    ("０１款", "01款包套", "01BT", [30, 65, 95, 130], [30, 45, 75, 90]),
    ("02号包套", "02款包套", "02BT", [30, 130], [30, 90]),
    ("03", "03款包套", "03BT", [20, 40, 130], [20, 40, 90]),
]


@pytest.mark.parametrize("front,back", zip(STYLES, STYLES[1:] + STYLES[:1]))
def test_download_mixed_trim(front, back):
    req = order(trim_style_outer=front[0], trim_style_inner=back[0])
    assert (req.trim_style_outer, req.trim_style_inner) == (front[1], back[1])
    key, raw, _ = main._cached_cad(req)
    download, _ = main._cached_cad_download(key, raw)
    doc = ezdxf.read(io.StringIO(download.decode()))
    ms = doc.modelspace()
    sections = sorted((e.dxf.insert.x, e.dxf.name) for e in ms.query("INSERT")
                      if e.dxf.layer == "A-DOOR-TRIM")
    assert [name for _, name in sections] == [front[2], back[2]]
    assert all(len(doc.blocks[name]) for _, name in sections)
    assert len([e for e in ms.query("INSERT") if e.dxf.layer == "A-DOOR-PANEL"
                and e.dxf.name in ("ZBPLS", "YBPLS")]) == 4

    expected = []
    for (section_x, _), width, height, offsets in zip(
            sections, [2080, 2000], [2540, 2500], [front[3], back[4]]):
        left = section_x + 150
        for offset in offsets:
            x1, x2, y = left + offset, left + width - offset, height - offset
            expected.append([(x1, 0), (x1, y), (x2, y), (x2, 0)])
    lines = [e.get_points("xy") for e in ms.query("LWPOLYLINE")
             if e.dxf.layer == "A-DOOR-TRIM" and not e.closed]
    assert sorted(lines) == sorted(expected)


@pytest.mark.parametrize("alias,canonical", [(s[0], s[1]) for s in STYLES] + [
    ("工字型包套", "工字形包套"), (" 工 字 型 ", "工字形包套"), ("工字形包套", "工字形包套")])
def test_weixin_and_saved_order_use_same_names(alias, canonical):
    fields = dict(has_inner=True, has_outer=True, trim_style_inner=alias, trim_style_outer=alias)
    form = review([{"key": k, "value": v} for k, v in fields.items()], []).form
    for result in (form, normalized_drawing_options(fields)):
        assert result["trim_style_inner"] == result["trim_style_outer"] == canonical


@pytest.mark.parametrize("side,label", [("inner", "内"), ("outer", "外")])
def test_unknown_trim_blocks_output_only_when_enabled(side, label):
    fields = {"trim_style_" + side: "工字形或斜包套", "has_" + side: True}
    with pytest.raises(HTTPException) as exc:
        main._cached_cad(order(**fields))
    assert exc.value.status_code == 400 and label + "包套款式" in exc.value.detail
    assert "没有对应图块" in review([{"key": k, "value": v} for k, v in fields.items()], []).required
    fields["has_" + side] = False
    main._validate_task_params(order(**fields).model_dump())


@pytest.mark.parametrize("changes", [{"has_outer_portal": True}, {"has_outer_portal2": True},
                                     {"has_outer_landscape": True}, {"trim_front_in": 0}, {"trim_back_in": -1}])
def test_invalid_trim_cannot_silently_disappear(changes):
    with pytest.raises(HTTPException) as exc:
        main._cached_cad(order(trim_style_outer="工字形", trim_style_inner="斜包套", **changes))
    assert exc.value.status_code == 400


def test_missing_trim_block_never_becomes_a_rectangle():
    doc = ezdxf.new()
    drawer = EzdxfDrawer(doc, doc.modelspace(), "hlt")
    with pytest.raises(ValueError, match="GZXBT"):
        drawer.insert_custom_block("GZXBT", (0, 0), layer="A-DOOR-TRIM")
    assert "GZXBT" not in doc.blocks


def test_read_only_check_reports_only_at_risk_tasks(tmp_path, capsys):
    tasks = [{"id": "T1", "params": {"trim_style_outer": "工字形", "zmls": "标配"}},
             {"id": "T2", "params": {"trim_style_outer": "工字形包套"}},
             {"id": "T3", "params": {"has_outer": False, "trim_style_outer": "旧款"}}]
    saved = tmp_path / "tasks_database.json"
    saved.write_text(json.dumps(tasks), encoding="utf-8")
    path = tmp_path / "weixin_intake.db"
    db = sqlite3.connect(path)
    with db:
        db.execute("CREATE TABLE drafts(content TEXT)")
        fields = [{"key": "has_inner", "value": True}, {"key": "trim_style_inner", "value": "03款"}]
        db.execute("INSERT INTO drafts VALUES (?)", (json.dumps({"fields": fields}),))
    db.close()
    before = path.read_bytes()
    audit(tmp_path)
    report = capsys.readouterr().out
    assert "T1" in report and "T2" not in report and "T3" not in report
    assert "外包套、正面拉手" in report and "1 份微信草稿" in report
    assert json.loads(saved.read_text(encoding="utf-8")) == tasks and path.read_bytes() == before
