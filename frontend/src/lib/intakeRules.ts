import { DEFAULT_FORM_DATA, type DoorFormData } from "./types";
import { inspectDoor, normalizeTrim } from "./doorChecks";
import { applyTrimRecommendations } from "./workshopRules";

type Key = keyof DoorFormData;
export const simpleProducts = ["牌匾", "铝艺栅栏", "雨棚", "其他"];
export const HEQI = "赫奇、98、97型材";
export const frameProfiles: Record<string, string> = {
  [HEQI]: "53/85",
  "46型材": "47/64",
  "王华常规型材": "45/65",
};

export function intakeDefaults(data: DoorFormData) {
  const blankOpeningProducts = ["平移门", "地弹簧门", "天弹簧门", ...simpleProducts];
  const withProductName = (product_name: string): DoorFormData => {
    if (product_name === "平移门") {
      return {
        ...data,
        product_name,
        sel_kx: "", sel_nk: "",
        door_type: "两定两开",
        has_pillar: false,
        fw_left_str: "55/55", fw_right_str: "55/55", fw_top_str: "235/235",
        threshold_type: "吊脚", has_dj: true, dj_height: 10,
        sliding_overlap: Number(data.sliding_overlap || 45),
      };
    }
    if (["地弹簧门", "天弹簧门"].includes(product_name)) {
      return {
        ...data,
        product_name,
        sel_kx: "", sel_nk: "",
        fw_left_str: "55/55", fw_right_str: "55/55", fw_top_str: "55/55",
        threshold_type: "吊脚", has_dj: true, dj_height: 10,
        sel_hys: product_name === "天弹簧门" ? "天弹簧" : "地弹簧",
      };
    }
    if (product_name === "庭院门") {
      return {
        ...data,
        product_name,
        sel_kx: data.sel_kx, sel_nk: data.sel_nk,
        left_gap: 0, right_gap: 0, top_gap: 0, bottom_gap: 0,
        fw_top_str: "0", threshold_type: "吊脚", has_dj: true, dj_height: Number.isFinite(data.dj_height) ? data.dj_height : 30,
      };
    }
    if (simpleProducts.includes(product_name)) {
      return { ...data, product_name, sel_kx: "", sel_nk: "" };
    }
    if (["庭院门", ...blankOpeningProducts].includes(data.product_name)) {
      // 离开专用产品时恢复普通门的开向、门缝和门框参数。
      return applyFrameDefaults({
        ...data,
        product_name,
        sel_kx: data.sel_kx, sel_nk: data.sel_nk,
        left_gap: 2, right_gap: 2, top_gap: 3, bottom_gap: 5, middle_gap: 2,
        threshold_type: "高低槛", th_str: "55/75", has_dj: false, dj_height: 0,
      });
    }
    return { ...data, product_name };
  };
  const applyFrameDefaults = (next: DoorFormData): DoorFormData => {
    const profile = frameProfiles[next.frame_process];
    if (profile && next.frame_process === data.frame_process && next.product_name === data.product_name) return next;
    if (profile || next.frame_process === "老工艺") {
      const section = profile || "55/70";
      return {
        ...next,
        fw_left_str: section,
        fw_right_str: section,
        fw_top_str: section,
        th_str: section,
        threshold_type: "高低槛",
        has_dj: false,
      };
    }
    if (next.door_type === "单门") {
      const rightOpen = !next.sel_kx.includes("左开");
      return {
        ...next,
        fw_left_str: rightOpen ? "55/85" : "55/62",
        fw_right_str: rightOpen ? "55/62" : "55/85",
        fw_top_str: "55/75",
        th_str: "55/75",
      };
    }
    if (["对开门", "子母门", "两定两开", "四开门", "折叠四开门"].includes(next.door_type)) {
      return { ...next, fw_left_str: "55/62", fw_right_str: "55/62", fw_top_str: "55/75", th_str: "55/75" };
    }
    return next;
  };
  const prepareIntake = (fields: Partial<DoorFormData>) => {
    const base = fields.product_name && fields.product_name !== data.product_name ? withProductName(fields.product_name) : data;
    let next = { ...base, ...fields };
    for (const prefix of ["", "back_"] as const) {
      const style = `${prefix}door_panel_style` as const;
      const a = `${prefix}panel_three_col_a` as const;
      const b = `${prefix}panel_three_col_b` as const;
      const c = `${prefix}panel_three_col_c` as const;
      if (fields[style] || fields[a] || fields[b] || fields[c] ||
          fields[`${prefix}panel_fill_a`] || fields[`${prefix}panel_fill_b`] || fields[`${prefix}panel_fill_c`]) {
        next.panel_preset = "";
        if (prefix) next.back_panel_same_as_front = false;
      }
      // CAD treats A+C as fixed before B. Do not let a default C swallow an explicit B.
      if (next[style] === "三列式布局" && fields[b]) {
        if (fields[c] && !fields[a]) next[a] = 0;
        else if (!fields[c]) next[c] = 0;
      }
    }
    if (next.has_outer) next.trim_style_outer = normalizeTrim(next.trim_style_outer);
    if (next.has_inner) next.trim_style_inner = normalizeTrim(next.trim_style_inner);
    for (const key of ["zmls", "fmls"] as const) {
      if (next[key].trim() === "标配") next[key] = "标配拉手";
    }
    if (fields.light_w && fields.light_h) next.use_light_size = true;
    if (fields.dw && fields.dh) next.use_light_size = false;
    if (fields.has_outer) {
      next.has_outer_portal = next.has_outer_portal2 = next.has_outer_landscape = false;
    }
    if ((next.door_type !== data.door_type || next.sel_kx !== data.sel_kx)
      && !["庭院门", ...blankOpeningProducts].includes(next.product_name)) {
      next = applyFrameDefaults(next);
    }
    return applyTrimRecommendations(data, next);
  };
  return { withProductName, applyFrameDefaults, prepareIntake };
}

const followUps: Partial<Record<Key, string>> = {
  ys: "门要做什么颜色？",
  sl: "这种规格一共需要几樘？",
  mshd: "门扇厚度是多少毫米？",
  sel_kx: "门是左开还是右开？",
  sel_nk: "是向内开还是向外开？",
  zmks: "正面做什么款式？",
  fmks: "反面做什么款式？",
  zmls: "正面拉手用哪一款？",
  fmls: "反面拉手用哪一款？",
  st_val: "锁体用哪种？",
  sel_hys: "开启机构用哪种？",
  trim_style_outer: "外包套做什么款式？",
  trim_style_inner: "内包套做什么款式？",
  fingerprint_lock: "需要指纹锁吗？需要的话，请给我型号。",
};

export function reviewIntake(data: DoorFormData, patch: Partial<DoorFormData>, questionFromModel = "",
  confirmed: Partial<DoorFormData> = {}) {
  const proposed = Object.keys(patch).length ? intakeDefaults(data).prepareIntake(patch) : data;
  const changed = (Object.keys(proposed) as Key[]).filter(k => proposed[k] !== data[k] && !k.startsWith("trim_auto") && !k.startsWith("trim_manual"));
  const linked = changed.filter(key => !Object.hasOwn(patch, key));
  const proposedIssues = inspectDoor(proposed);
  const reviewIssues = proposedIssues.filter(issue => changed.includes(issue.key));
  const defaults = !proposed.use_light_size
    ? (["dw", "dh"] as const).filter(k => proposed[k] === DEFAULT_FORM_DATA[k] && patch[k] === undefined && confirmed[k] !== proposed[k])
    : [];
  const conflicts: string[] = [];
  for (const [name, style] of [["正面", proposed.zmks], ["反面", proposed.fmks]]) {
    if (/门板(?:设置|样式|布局)|[两二三23]列式|锁边\s*\d|中间板子?\s*\d/.test(style)) {
      conflicts.push(name + "款式中混有门板设置，请重新发送该面款名和门板设置");
    }
  }
  for (const prefix of ["", "back_"] as const) {
    const side = prefix ? "反面" : "正面";
    const style = proposed[`${prefix}door_panel_style`];
    const widths = [patch[`${prefix}panel_three_col_a`], patch[`${prefix}panel_three_col_b`], patch[`${prefix}panel_three_col_c`]];
    if (widths.some(Boolean) && style !== "三列式布局") conflicts.push(side + "门板分区宽度需要三列式布局");
    if (widths.every(Boolean)) conflicts.push(side + "三列门板请只指定两个区宽，另一区自动计算");
    if (style === "无造型" && (patch[`${prefix}panel_fill_a`] || patch[`${prefix}panel_fill_b`] || patch[`${prefix}panel_fill_c`])) {
      conflicts.push(side + "门板有填充，请确认门板样式");
    }
  }
  const hasLight = patch.light_w !== undefined || patch.light_h !== undefined;
  const hasFrame = patch.dw !== undefined || patch.dh !== undefined;
  if (hasLight && hasFrame) conflicts.push("同时存在见光与总尺寸，请只选一组");
  if (hasLight && !data.use_light_size && !(patch.light_w && patch.light_h)) conflicts.push("切换到见光录入前，请补齐见光宽高");
  if (hasFrame && data.use_light_size && !(patch.dw && patch.dh)) conflicts.push("切换到总尺寸前，请补齐总宽高");
  if ((patch.trim_front_in || patch.trim_style_outer) && !proposed.has_outer) conflicts.push("外包套尺寸需要同时启用外包套");
  if ((patch.trim_back_in || patch.trim_style_inner) && !proposed.has_inner) conflicts.push("内包套尺寸需要同时启用内包套");
  if (patch.qc_height && proposed.sel_qc === "无") conflicts.push("请确认气窗类型");
  if (patch.mid_clear_width && !["四开门","折叠四开门","两定两开"].includes(proposed.door_type)) conflicts.push("当前门型不适用中门宽");
  if (patch.mother_door_width && proposed.door_type !== "子母门") conflicts.push("母门宽仅适用于子母门");
  const missing = proposedIssues.find(i => !i.warning);
  const defaultType = proposed.door_type === DEFAULT_FORM_DATA.door_type && !patch.door_type && !confirmed.door_type && !simpleProducts.includes(proposed.product_name);
  const pending = conflicts[0] || questionFromModel || reviewIssues.find(i => !i.warning)?.message ||
    (defaults.length ? "门框" + defaults.map(k => k === "dw" ? "总宽" : "高度").join("和") + "是多少毫米？" :
      missing?.key === "dhdw" ? "这单的订货单位或客户怎么称呼？" :
      defaultType ? "门型是单门、对开门，还是其他类型？" :
      missing ? (followUps[missing.key] || "还需核对：" + missing.message + "。可以补充一下吗？") :
      "");
  const question = pending || (changed.length ? "必填项已齐，请核对后确认填入。" : "表单必填项已齐，还有要调整的吗？");
  return { proposed, changed, linked, reviewIssues, defaults, conflicts, pending, question };
}
