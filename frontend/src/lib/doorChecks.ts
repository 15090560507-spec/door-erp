import { TRIM_STYLES, type DoorFormData } from "./types";
import { activeSides } from "./workshopRules";

export type DoorIssue = { key: keyof DoorFormData; message: string; warning?: boolean };

// Match whole workshop names only. Unmapped custom text must not select a CAD block.
export function normalizeTrim(value: string) {
  const stem = value.normalize("NFKC").replace(/\s/g, "").replace(/(包套|门套)$/, "");
  if (["工字", "工字形", "工字型"].includes(stem)) return "工字形包套";
  if (["平", "斜", "阶梯"].includes(stem)) return stem + "包套";
  const number = stem.match(/^(0[123])(?:款|号)?$/);
  return number ? number[1] + "款包套" : value.trim();
}

export function requiredDoorFields(data: DoorFormData) {
  const issues: DoorIssue[] = [];
  const add = (key: keyof DoorFormData, message: string) => issues.push({ key, message });
  const isSimpleProduct = ["牌匾", "铝艺栅栏", "雨棚", "其他"].includes(data.product_name);
  if (!data.dhdw.trim()) add("dhdw", "订货单位");
  if (!data.sl.trim()) add("sl", "数量(樘)");
  if (!data.product_name.trim()) add("product_name", "产品名称");
  if (!data.ys.trim()) add("ys", "颜色");
  if (isSimpleProduct) {
    if (!data.dw || data.dw <= 0) add("dw", "宽度");
    if (!data.dh || data.dh <= 0) add("dh", "高度");
    return issues;
  }
  if (!data.mshd || Number(data.mshd) <= 0) add("mshd", "门扇厚度");
  if (!data.sel_kx.trim()) add("sel_kx", "左右开向");
  if (!data.sel_nk.trim()) add("sel_nk", "内外开向");
  if (!data.zmks.trim()) add("zmks", "正面款式");
  if (!data.fmks.trim()) add("fmks", "反面款式");
  if (!data.zmls.trim()) add("zmls", "正面拉手");
  if (!data.fmls.trim()) add("fmls", "反面拉手");
  if (!data.st_val.trim()) add("st_val", "锁体类型");
  if (!data.sel_hys.trim()) add("sel_hys", "开启机构");
  if (!data.fingerprint_lock.trim()) add("fingerprint_lock", "指纹锁");
  if (data.use_light_size) {
    if (!data.light_w || data.light_w <= 0) add("light_w", "见光宽(W)");
    if (!data.light_h || data.light_h <= 0) add("light_h", "见光高(H)");
  } else {
    if (!data.dw || data.dw <= 0) add("dw", "门框总宽(W)");
    if (!data.dh || data.dh <= 0) add("dh", "门框总高(H)");
  }
  if (data.is_arch_door) {
    if (!data.arch_spring_height || data.arch_spring_height <= 0) add("arch_spring_height", "起弧高度");
    if (data.dh && data.arch_spring_height >= data.dh) add("arch_spring_height", "起弧高度需小于门框总高");
  }
  if (data.has_outer) {
    if (!data.trim_front_in || data.trim_front_in <= 0) add("trim_front_in", "外包套宽");
    if (!data.trim_style_outer.trim()) add("trim_style_outer", "外包套款式");
    else if (!TRIM_STYLES.includes(normalizeTrim(data.trim_style_outer))) add("trim_style_outer", "外包套款式没有对应图块，请重新选择");
  }
  if (data.has_outer_portal) {
    if (!data.outer_portal_pillar_width || data.outer_portal_pillar_width <= 0) add("outer_portal_pillar_width", "门柱宽度");
    if (!data.outer_portal_header_height || data.outer_portal_header_height <= 0) add("outer_portal_header_height", "门头高度");
  }
  if (data.has_outer_landscape) {
    if (!data.outer_landscape_left_width || data.outer_landscape_left_width <= 0) add("outer_landscape_left_width", "左景宽度");
    if (!data.outer_landscape_right_width || data.outer_landscape_right_width <= 0) add("outer_landscape_right_width", "右景宽度");
    if (!data.outer_landscape_top_height || data.outer_landscape_top_height <= 0) add("outer_landscape_top_height", "上景高度");
  }
  if (data.has_inner) {
    if (!data.trim_back_in || data.trim_back_in <= 0) add("trim_back_in", "内包套宽");
    if (!data.trim_style_inner.trim()) add("trim_style_inner", "内包套款式");
    else if (!TRIM_STYLES.includes(normalizeTrim(data.trim_style_inner))) add("trim_style_inner", "内包套款式没有对应图块，请重新选择");
  }
  if (data.threshold_type === "吊脚" && (!Number.isFinite(data.dj_height) || data.dj_height < 0)) {
    add("dj_height", "吊脚高度");
  }
  if (data.is_integrated_door) {
    if (!data.integrated_panel_height || data.integrated_panel_height <= 0) add("integrated_panel_height", "封板高度");
    if (!data.integrated_press_top_rail || data.integrated_press_top_rail <= 0) add("integrated_press_top_rail", "封板压框尺寸");
    if (!data.integrated_glass_height || data.integrated_glass_height <= 0) add("integrated_glass_height", "上方玻璃高度");
  }
  if (data.handle_size && !/^\s*\d+(\.\d+)?\s*[*xX×]\s*\d+(\.\d+)?\s*$/.test(data.handle_size)) {
    add("handle_size", "拉手尺寸格式请填写为 40*800 或 800*40");
  }
  if (!Number.isFinite(Number(data.lock_core_height)) || Number(data.lock_core_height) <= 0) {
    add("lock_core_height", "锁芯离地高度请输入大于0的有效数值（mm）");
  }
  return issues;
}

export function validateDoorForm(data: DoorFormData): string | null {
  const issues = requiredDoorFields(data);
  const specific = issues.find(i => i.key === "handle_size" || i.key === "lock_core_height");
  if (specific) return specific.message;
  return issues.length ? "请填写以下必填项：" + issues.map(i => i.message).join("、") : null;
}

export function inspectDoor(data: DoorFormData) {
  const issues = requiredDoorFields(data);
  const error = (key: keyof DoorFormData, message: string) => issues.push({ key, message });
  if (["牌匾", "铝艺栅栏", "雨棚", "其他"].includes(data.product_name)) return issues;
  if (data.sl.trim() && !/^[1-9]\d*\s*樘?$/.test(data.sl.trim())) error("sl", "数量须为正整数");
  const w = data.use_light_size ? "light_w" : "dw";
  const h = data.use_light_size ? "light_h" : "dh";
  if (data[w] > 12000 || (data[w] > 0 && data[w] < 200)) error(w, "宽度异常，请核对毫米单位");
  if (data[h] > 8000 || (data[h] > 0 && data[h] < 500)) error(h, "高度异常，请核对毫米单位");
  if (data.mshd && (!Number.isFinite(Number(data.mshd)) || Number(data.mshd) > 300)) error("mshd", "门扇厚度异常");
  if (Number(data.lock_core_height) >= data[h] && data[h] > 0) error("lock_core_height", "锁芯高度不能高于门体");
  if (data.sel_qc !== "无" && !(data.qc_height > 0)) error("qc_height", "气窗高度须大于 0");
  if (!data.use_light_size && ["四开门", "折叠四开门", "两定两开"].includes(data.door_type)
    && data.mid_clear_width > 0 && data.mid_clear_width >= data.dw) error("mid_clear_width", "中门宽必须小于总宽");
  const active = activeSides(data);
  for (const side of ["front", "back"] as const) {
    for (const field of ["lr", "top"] as const) {
      const key = `overlap_${side}_${field}` as const;
      if (active[side] && data[key] !== 10) issues.push({ key, warning: true,
        message: (side === "front" ? "外" : "内") + "包套" + (field === "lr" ? "左右" : "上") + "压框建议 10 mm" });
    }
  }
  return issues;
}
