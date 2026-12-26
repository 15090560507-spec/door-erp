import io

import ezdxf
import pytest

from drawing import EzdxfDrawer, run_integrated_system
from main import build_cad_params
from models import CADRequest


@pytest.mark.parametrize("style,closer", [("明合页", False), ("明合页+闭门器", True)])
@pytest.mark.parametrize("direction", ["内开", "外开"])
@pytest.mark.parametrize("door,leaves", [("单门", 1), ("对开门", 2)])
def test_visible_hinges_in_exported_dxf(style, closer, direction, door, leaves):
    req = CADRequest(door_type=door, dw=900 * leaves, dh=2400, sel_kx="右开", sel_nk=direction,
                     sel_hys=style, hysl="3个/扇")
    msg, buf = run_integrated_system(*build_cad_params(req))
    assert buf, msg
    msp = ezdxf.read(io.StringIO(buf.getvalue())).modelspace()
    blocks = [e.dxf for e in msp.query("INSERT") if e.dxf.insert.x < 5000]
    hinges = [e for e in blocks if e.name == "kcx" and e.layer == "A-DOOR-FRAME"]
    closers = [e for e in blocks if e.name == "bmq" and e.layer == "A-DOOR-PANEL"]
    assert len(hinges) == 3 * leaves
    assert len(closers) == (leaves if closer else 0)
    assert len({e.insert.x for e in hinges}) == leaves
    assert len({e.insert.y for e in hinges}) == 3
    for e in hinges + closers:
        assert (e.insert.x > 1200) == (direction == "内开"), e.insert


def test_missing_hinge_block_does_not_draw_a_placeholder():
    doc = ezdxf.new()
    drawer = EzdxfDrawer(doc, doc.modelspace(), "kcx")
    with pytest.raises(ValueError, match="kcx"):
        drawer.insert_hinge_block((0, 0))
    assert not len(doc.modelspace())
