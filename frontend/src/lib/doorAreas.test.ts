import assert from "node:assert/strict";
import test from "node:test";

import { calculateDoorAreas, openingDimensions, resolveFrameDimensions } from "./doorAreas.ts";

test("four-leaf annotations follow center edges, independently of total size input", () => {
  for (const door_type of ["四开门", "折叠四开门"]) {
    for (const has_pillar of [false, true]) {
      for (const sel_nk of ["内开", "外开"]) {
        for (const use_light_size of [false, true]) {
          const dims = openingDimensions({
            door_type, sel_nk, has_pillar, use_light_size, mid_clear_width: 900, pillar_width_str: "55/85",
            dw: 2400, dh: 2100, light_w: 2230, light_h: 1965, fw_top_str: "53/85", th_str: "18/50",
            fw_left_str: "53/85", fw_right_str: "53/85", threshold_type: "高低槛", sel_qc: "玻璃", qc_height: 400,
          } as never);
          assert.equal(dims.lightWidth, has_pillar && sel_nk === "外开" ? 870 : 900);
          assert.equal(dims.innerWidth, has_pillar && sel_nk === "内开" ? 930 : 900);
          assert.equal(dims.lightHeight, 1965);
          assert.equal(dims.innerHeight, 2029);
        }
      }
    }
  }
});

test("profile openings and light input keep their dimensions when views swap", () => {
  for (const sel_nk of ["内开", "外开", "内外开"]) {
    const profile = {
      sel_nk, dw: 900, dh: 2100, door_type: "单门", threshold_type: "高低槛",
      fw_left_str: "53/85", fw_right_str: "53/85", fw_top_str: "53/85", th_str: "18/50",
    };
    assert.deepEqual(openingDimensions(profile as never), {
      lightWidth: 730, lightHeight: 1965, innerWidth: 794, innerHeight: 2029,
      lightFace: sel_nk === "外开" ? "背面" : "正面", innerFace: sel_nk === "外开" ? "正面" : "背面",
    });
    assert.deepEqual(resolveFrameDimensions({ ...profile, dw: 0, dh: 0, use_light_size: true,
      light_w: 730, light_h: 1965 } as never), { width: 900, height: 2100 });
  }
});

const base = {
  dw: 1000,
  dh: 2000,
  use_light_size: false,
  sel_qc: "无",
  qc_height: 0,
  has_mm: true,
  mm_height: 200,
  has_outer: false,
  has_outer_portal: false,
  has_outer_portal2: false,
  has_outer_landscape: false,
  trim_front_in: 100,
  overlap_front: 20,
  overlap_front_lr: 20,
  overlap_front_top: 20,
  has_inner: false,
  trim_back_in: 80,
  overlap_back: 10,
  overlap_back_lr: 10,
  overlap_back_top: 10,
};

function closeTo(actual: number, expected: number) {
  assert.ok(Math.abs(actual - expected) < 0.000001, `${actual} != ${expected}`);
}

test("lintel belongs to outer trim when outer trim exists", () => {
  const areas = calculateDoorAreas({ ...base, has_outer: true } as never);
  closeTo(areas.lintelArea, 0.192);
  closeTo(areas.frontTrimArea, 0.6048);
  closeTo(areas.backTrimArea, 0);
});

test("lintel belongs to inner trim when only inner trim exists", () => {
  const areas = calculateDoorAreas({ ...base, has_inner: true } as never);
  closeTo(areas.lintelArea, 0.196);
  closeTo(areas.frontTrimArea, 0);
  closeTo(areas.backTrimArea, 0.5558);
});

test("lintel is not charged twice when both trims exist", () => {
  const areas = calculateDoorAreas({ ...base, has_outer: true, has_inner: true } as never);
  closeTo(areas.lintelArea, 0.192);
  closeTo(areas.frontTrimArea, 0.6048);
  closeTo(areas.backTrimArea, 0.3598);
});

test("lintel is not charged without trim", () => {
  const areas = calculateDoorAreas(base as never);
  closeTo(areas.lintelArea, 0);
  closeTo(areas.frontTrimArea, 0);
  closeTo(areas.backTrimArea, 0);
});
