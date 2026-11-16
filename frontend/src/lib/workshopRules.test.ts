import test from "node:test";
import assert from "node:assert/strict";
import { applyTrimRecommendations, trimRecommendationWarnings, automaticWorkshopNotes } from "./workshopRules.ts";
const base = { sel_hys: "标配合页", sel_nk: "外开", has_outer: true, has_inner: true,
  overlap_front_lr: 20, overlap_front_top: 20, overlap_back_lr: 25, overlap_back_top: 30 };
test("detachable outside hinges set only outer LR/top when rule is entered", () => {
  const next = applyTrimRecommendations(base, { ...base, sel_hys: "可拆卸合页" });
  assert.deepEqual([next.overlap_front_lr, next.overlap_front_top, next.overlap_back_lr, next.overlap_back_top], [10, 10, 25, 30]);
  assert.equal(base.overlap_front_lr, 20);
});
test("inside opening and selecting trim last apply the matching rule", () => {
  const before = { ...base, sel_hys: "可拆卸合页", sel_nk: "内开", has_inner: false };
  const next = applyTrimRecommendations(before, { ...before, has_inner: true });
  assert.deepEqual([next.overlap_back_lr, next.overlap_back_top, next.overlap_front_lr], [10, 10, 20]);
  const outer = { ...before, sel_nk: "外开", has_outer: false };
  assert.equal(applyTrimRecommendations(outer, { ...outer, has_outer: true }).overlap_front_lr, 10);
});
test("custom saved values survive edits/reopening and warnings do not force values", () => {
  const saved = { ...base, sel_hys: "可拆卸合页" };
  const edited = applyTrimRecommendations(saved, { ...saved, overlap_front_top: 35 });
  assert.equal(edited.overlap_front_lr, 20); assert.equal(edited.overlap_front_top, 35);
  assert.deepEqual(applyTrimRecommendations(edited, edited), edited);
  assert.equal(trimRecommendationWarnings(edited).length, 1);
  assert.equal(trimRecommendationWarnings(base).length, 0);
});
test("direction switch targets inner side without overwriting outer custom values", () => {
  const before = { ...base, sel_hys: "可拆卸合页" };
  const next = applyTrimRecommendations(before, { ...before, sel_nk: "内开" });
  assert.equal(next.overlap_front_lr, 20); assert.equal(next.overlap_back_lr, 10); assert.equal(next.overlap_back_top, 10);
});
test("automatic notes are derived without accumulating old options", () => {
  assert.deepEqual(automaticWorkshopNotes({ frame_assembly: "", installation_method: "", glass_spec: "" }), []);
  assert.deepEqual(automaticWorkshopNotes({ frame_assembly: "框套分体", installation_method: "拉片安装", glass_spec: " 6mm " }), ["框套分体", "拉片安装", "玻璃规格=6mm"]);
  assert.deepEqual(automaticWorkshopNotes({ frame_assembly: "框套一体", installation_method: "", glass_spec: "" }), ["框套一体"]);
});

test("switching direction restores only auto-generated defaults on the opposite trim", () => {
  const defaults = { ...base, overlap_back_lr: 20, overlap_back_top: 20 };
  const outside = applyTrimRecommendations(defaults, { ...defaults, sel_hys: "可拆卸合页" });
  assert.deepEqual([outside.overlap_front_lr, outside.overlap_back_lr], [10, 20]);
  const inside = applyTrimRecommendations(outside, { ...outside, sel_nk: "内开" });
  assert.deepEqual([inside.overlap_front_lr, inside.overlap_front_top, inside.overlap_back_lr, inside.overlap_back_top], [20, 20, 10, 10]);
  const changed = applyTrimRecommendations(inside, { ...inside, overlap_back_lr: 25 });
  const again = applyTrimRecommendations(changed, { ...changed, sel_nk: "外开" });
  assert.deepEqual([again.overlap_front_lr, again.overlap_back_lr, again.overlap_back_top], [10, 25, 20]);
  const reenter = applyTrimRecommendations(again, { ...again, sel_nk: "内开" });
  assert.equal(reenter.overlap_back_lr, 25);
  const legacy = { ...defaults, sel_hys: "可拆卸合页", overlap_front_lr: 10 };
  assert.equal(applyTrimRecommendations(legacy, { ...legacy, sel_nk: "内开" }).overlap_front_lr, 10);
});
