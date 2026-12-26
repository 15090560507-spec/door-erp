// One JSON request over stdin. Never place customer data in command arguments.
const { readFileSync } = require("node:fs");
const { reviewIntake, simpleProducts } = require("./dist/intakeRules.js");
const { inspectDoor } = require("./dist/doorChecks.js");
const { DEFAULT_FORM_DATA } = require("./dist/types.js");
const { patch } = JSON.parse(readFileSync(0, "utf8"));
// Even a partial clear opening should ask for the other dimension, not both frame dimensions.
const simple = simpleProducts.includes(patch.product_name);
const light = !simple && (patch.light_w != null || patch.light_h != null);
const { proposed, conflicts } = reviewIntake({ ...DEFAULT_FORM_DATA, use_light_size: light }, patch);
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
process.stdout.write(JSON.stringify({ issues: Object.fromEntries(issues), defaults, checks: conflicts }));
