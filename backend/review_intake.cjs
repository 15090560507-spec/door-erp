// One JSON request over stdin. Never place customer data in command arguments.
const { readFileSync } = require("node:fs");
const { reviewIntake, simpleProducts } = require("./dist/intakeRules.js");
const { inspectDoor } = require("./dist/doorChecks.js");
const { DEFAULT_FORM_DATA } = require("./dist/types.js");
const { patch, base, inspectOnly } = JSON.parse(readFileSync(0, "utf8"));
if (inspectOnly) {
  // Inspect the saved geometry, not the result of applying a new intake patch.
  const data = { ...DEFAULT_FORM_DATA, ...base };
  for (const [key, value] of Object.entries(DEFAULT_FORM_DATA)) {
    if (typeof value === "string") data[key] = String(data[key] ?? "");
  }
  const issues = Object.fromEntries(inspectDoor(data).filter(i => !i.warning).map(i => [i.key, i.message]));
  process.stdout.write(JSON.stringify({ issues, checks: [], optional: {}, defaults: [], proposed: base }));
  return;
}
function reviewed(data) {
  // An explicitly chosen default width must survive the detachable-hinge recommendation.
  const manual = Object.keys(patch).filter(k => k.startsWith("overlap_"));
  if (manual.length) {
    data = { ...data, trim_manual_fields: [...new Set([...(data.trim_manual_fields || []), ...manual])],
      trim_auto_fields: (data.trim_auto_fields || []).filter(k => !manual.includes(k)) };
  }
  const result = reviewIntake(data, patch);
  for (const [face, side, label] of [["front", "outer", "外"], ["back", "inner", "内"]]) {
    const fields = ["lr", "top"].map(k => "overlap_" + face + "_" + k);
    if (fields.some(k => Object.hasOwn(patch, k)) && !result.proposed["has_" + side]) {
      result.conflicts.push(label + "包套压框需要同时启用" + label + "包套");
    }
  }
  return result;
}
if (base) {
  // Run the same linked changes as the web form without backfilling defaults into older orders.
  const original = { ...DEFAULT_FORM_DATA, ...base };
  const { proposed, conflicts } = reviewed(original);
  const delta = Object.fromEntries(Object.entries(proposed).filter(([k, v]) => v !== original[k]));
  const issues = Object.fromEntries(inspectDoor(proposed).filter(i => !i.warning).map(i => [i.key, i.message]));
  process.stdout.write(JSON.stringify({ proposed: { ...base, ...delta }, issues, checks: conflicts, optional: {}, defaults: [] }));
  return;
}
// Even a partial clear opening should ask for the other dimension, not both frame dimensions.
const simple = simpleProducts.includes(patch.product_name);
const light = !simple && (patch.light_w != null || patch.light_h != null);
const { proposed, conflicts } = reviewed({ ...DEFAULT_FORM_DATA, use_light_size: light });
const issues = new Map();
const defaults = [];

// A prefilled value is not evidence that the sender confirmed the specification.
for (const [key, label] of [["product_name", "产品名称"], ["sl", "数量"]]) {
  if (!Object.hasOwn(patch, key)) defaults.push(label + " " + proposed[key]);
}
if (!simple && !patch.door_type && proposed.door_type === DEFAULT_FORM_DATA.door_type) {
  issues.set("door_type", "门型");
}
if (!light) {
  if (!patch.dw) issues.set("dw", simple ? "宽度" : "门框总宽");
  if (!patch.dh) issues.set("dh", simple ? "高度" : "门框总高");
}
if (!simple) {
  if (proposed.has_outer && !patch.trim_front_in) issues.set("trim_front_in", "外包套宽");
  if (proposed.has_inner && !patch.trim_back_in) issues.set("trim_back_in", "内包套宽");
  if (proposed.sel_qc !== "无" && !patch.qc_height) issues.set("qc_height", "气窗高");
}
for (const { key, message, warning } of inspectDoor(proposed)) {
  if (!warning) issues.set(key, message);
}
// Ask about the order fields supported by intake, not internal drawing controls.
// Explicit false (no trim / pillar) is an answer, not a missing value.
const optional = {};
function ask(key, label, unit) {
  if (Object.hasOwn(patch, key) || issues.has(key)) return;
  const value = proposed[key];
  optional[key] = label + (unit !== undefined && value ? "（预填 " + value + unit + "）" : "");
}
ask("ddh", "订单号");
ask("gdmc", "项目名称");
ask("dhrq", "交货日期");
ask("material", "材料厚度", "");
ask("sm", "车间生产批注（可跳过）");
if (!simple) {
  ask("qh", "墙厚");
  ask("handle_size", "拉手尺寸");
  ask("hysl", "合页数量", "");
  ask("lock_core_height", "锁芯离地高度", "mm");
  ask("frame_assembly", "框套一体或分体");
  ask("installation_method", "安装方式");
  ask("sel_qc", "气窗（玻璃／封闭／无）");
  ask("glass_spec", "玻璃规格");
  ask("has_pillar", "是否要立柱");
  if (!patch.trim_front_in && !patch.trim_style_outer) ask("has_outer", "是否要外包套（默认有）");
  if (!patch.trim_back_in && !patch.trim_style_inner) ask("has_inner", "是否要内包套");
  if (proposed.door_type === "子母门") ask("mother_door_width", "母门单扇宽", "mm");
  if (["四开门", "折叠四开门", "两定两开"].includes(proposed.door_type)) ask("mid_clear_width", "中门宽");
}
process.stdout.write(JSON.stringify({ issues: Object.fromEntries(issues), defaults, checks: conflicts, optional, proposed }));
