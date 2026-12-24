import type { DoorFormData } from "@/lib/types";

export type DoorAreaMetrics = {
  frameWidth: number;
  frameHeight: number;
  frameArea: number;
  hasFrontOuter: boolean;
  hasInnerTrim: boolean;
  frontOuterWidth: number;
  frontOuterHeight: number;
  backOuterWidth: number;
  backOuterHeight: number;
  outerWidth: number;
  outerHeight: number;
  outerArea: number;
  lintelArea: number;
  frontTrimArea: number;
  backTrimArea: number;
  trimArea: number;
};

function numeric(value: unknown): number {
  const parsed = Number(value || 0);
  return Number.isFinite(parsed) ? parsed : 0;
}

function numericOr(value: unknown, fallback: unknown): number {
  return value === undefined || value === null ? numeric(fallback) : numeric(value);
}

function exposedSize(width: unknown, overlap: unknown): number {
  return Math.max(0, numeric(width) - numeric(overlap));
}

function frameDeductions(params: DoorFormData, large: boolean) {
  const section = (value: string) => {
    const parts = String(value ?? "").split(/[/,，]/).slice(0, 2);
    if (parts.some(part => !part.trim() || !Number.isFinite(Number(part)))) return 60;
    return large ? Math.max(...parts.map(Number)) : Math.min(...parts.map(Number));
  };
  if (params.product_name === "平移门") return { width: 110, height: 235 };
  if (["地弹簧门", "天弹簧门"].includes(params.product_name)) return { width: 110, height: 55 };
  const symmetricFrame = ["对开门", "子母门", "两定两开", "四开门", "折叠四开门"].includes(params.door_type)
    && params.fw_left_str === "55/85" && params.fw_right_str === "55/62";
  const bottom = params.threshold_type === "吊脚" || params.has_dj ? 0
    : params.threshold_type === "平底槛" ? Math.max(0, numeric(params.pdk)) : section(params.th_str);
  return {
    width: section(symmetricFrame ? params.fw_right_str : params.fw_left_str) + section(params.fw_right_str),
    height: section(params.fw_top_str) + bottom,
  };
}

export function resolveFrameDimensions(params: DoorFormData): { width: number; height: number } {
  const stored = { width: numeric(params.dw), height: numeric(params.dh) };
  if (!params.use_light_size) return stored;

  const lightWidth = numeric(params.light_w);
  const lightHeight = numeric(params.light_h);
  if (lightWidth <= 0 || lightHeight <= 0) return stored;

  const deduction = frameDeductions(params, true);
  return {
    width: Math.max(300, lightWidth + deduction.width),
    height: Math.max(600, lightHeight + deduction.height),
  };
}

function middleOpeningWidths(params: DoorFormData) {
  const inward = params.sel_nk === "内外开" || params.sel_nk?.includes("内开");
  const gap = Math.max(0, numeric(params.middle_gap));
  const pillars = String(params.pillar_width_str || "55/85").split(/[/,，]/).slice(0, 2).map(Number);
  const delta = params.has_pillar ? Math.max(...pillars) - Math.min(...pillars) : 0;
  // 中门输入值是正面宽度。两视图立柱中心不变，两侧各扣半个大小边差。
  const legacyInner = 2 * numeric(params.mid_door_width) + gap * (params.has_pillar ? 3 : 1);
  const front = numeric(params.mid_clear_width) > 0
    ? numeric(params.mid_clear_width) : Math.max(0, legacyInner - (inward ? delta : 0));
  return { front, light: front - (inward ? 0 : delta), inner: front + (inward ? delta : 0) };
}

export function openingDimensions(params: DoorFormData) {
  const frame = resolveFrameDimensions(params);
  const light = frameDeductions(params, true);
  const inner = frameDeductions(params, false);
  const inward = params.sel_nk === "内外开" || params.sel_nk?.includes("内开");
  const frontOnly = ["平移门", "地弹簧门", "天弹簧门"].includes(params.product_name);
  const fourLeaf = ["四开门", "折叠四开门"].includes(params.door_type);
  const middle = fourLeaf || params.door_type === "两定两开" ? middleOpeningWidths(params) : null;
  const lightWidth = middle && (fourLeaf || !params.use_light_size) ? middle.light : frame.width - light.width;
  const innerWidth = middle && fourLeaf ? middle.inner : frame.width - inner.width;
  return {
    ...(middle && { middleFrontWidth: middle.front }),
    lightWidth: Math.max(0, lightWidth), lightHeight: Math.max(0, frame.height - light.height),
    innerWidth: Math.max(0, innerWidth), innerHeight: Math.max(0, frame.height - inner.height),
    lightFace: frontOnly || inward ? "正面" : params.sel_nk ? "背面" : "待选开向",
    innerFace: frontOnly ? "正面" : inward ? "背面" : params.sel_nk ? "正面" : "待选开向",
  };
}

export function calculateDoorAreas(params: DoorFormData): DoorAreaMetrics {
  const resolvedFrame = resolveFrameDimensions(params);
  const frameWidth = resolvedFrame.width;
  const baseFrameHeight = resolvedFrame.height;
  // CAD treats dh as the door portion below the transom; quoting uses the full frame height.
  const hasTransom = ["玻璃", "封闭"].includes(String(params.sel_qc || "").trim());
  const transomHeight = hasTransom ? Math.max(0, numeric(params.qc_height)) : 0;
  const frameHeight = baseFrameHeight + transomHeight;
  const hasFrontOuter = Boolean(
    params.has_outer ||
    params.has_outer_portal ||
    params.has_outer_portal2 ||
    params.has_outer_landscape,
  );
  const hasInnerTrim = Boolean(params.has_inner);

  const frontOverlapLr = numericOr(params.overlap_front_lr, params.overlap_front);
  const frontOverlapTop = numericOr(params.overlap_front_top, params.overlap_front);
  const backOverlapLr = numericOr(params.overlap_back_lr, params.overlap_back);
  const backOverlapTop = numericOr(params.overlap_back_top, params.overlap_back);

  const frontOuterLeftWidth = params.has_outer
    ? exposedSize(params.trim_front_in, frontOverlapLr)
    : params.has_outer_portal
      ? exposedSize(params.outer_portal_pillar_width, frontOverlapLr)
      : params.has_outer_portal2
        ? exposedSize(params.outer_portal2_pillar_width, params.outer_portal2_lr_overlap)
        : params.has_outer_landscape
          ? exposedSize(params.outer_landscape_left_width, params.outer_landscape_left_overlap)
          : 0;
  const frontOuterRightWidth = params.has_outer
    ? exposedSize(params.trim_front_in, frontOverlapLr)
    : params.has_outer_portal
      ? exposedSize(params.outer_portal_pillar_width, frontOverlapLr)
      : params.has_outer_portal2
        ? exposedSize(params.outer_portal2_pillar_width, params.outer_portal2_lr_overlap)
        : params.has_outer_landscape
          ? exposedSize(params.outer_landscape_right_width, params.outer_landscape_right_overlap)
          : 0;
  const frontOuterTopHeight = params.has_outer
    ? exposedSize(params.trim_front_in, frontOverlapTop)
    : params.has_outer_portal
      ? exposedSize(params.outer_portal_header_height, frontOverlapTop)
      : params.has_outer_portal2
        ? exposedSize(params.outer_portal2_header_height, params.outer_portal2_top_overlap)
        : params.has_outer_landscape
          ? exposedSize(params.outer_landscape_top_height, params.outer_landscape_top_overlap)
          : 0;
  const innerTrimSide = hasInnerTrim
    ? exposedSize(params.trim_back_in, backOverlapLr)
    : 0;
  const innerTrimTop = hasInnerTrim
    ? exposedSize(params.trim_back_in, backOverlapTop)
    : 0;

  const frontOuterWidth = frameWidth + frontOuterLeftWidth + frontOuterRightWidth;
  const frontOuterHeight = frameHeight + frontOuterTopHeight;
  const backOuterWidth = frameWidth + innerTrimSide * 2;
  const backOuterHeight = frameHeight + innerTrimTop;

  // 正面外装饰决定正式外围规格；仅有内包套时才采用反面外围。
  const outerWidth = hasFrontOuter
    ? frontOuterWidth
    : hasInnerTrim
      ? backOuterWidth
      : frameWidth;
  const outerHeight = hasFrontOuter
    ? frontOuterHeight
    : hasInnerTrim
      ? backOuterHeight
      : frameHeight;

  const frameArea = frameWidth > 0 && frameHeight > 0
    ? frameWidth * frameHeight * 0.000001
    : 0;
  const frontTrimBaseArea = hasFrontOuter
    ? Math.max(0, frontOuterWidth * frontOuterHeight * 0.000001 - frameArea)
    : 0;
  const backTrimBaseArea = hasInnerTrim
    ? Math.max(0, backOuterWidth * backOuterHeight * 0.000001 - frameArea)
    : 0;
  const lintelHeight = params.has_mm ? Math.max(0, numeric(params.mm_height)) : 0;
  const lintelOverlap = hasFrontOuter ? frontOverlapLr : hasInnerTrim ? backOverlapLr : 0;
  const lintelWidth = Math.max(0, frameWidth - lintelOverlap * 2);
  const lintelArea = (hasFrontOuter || hasInnerTrim) && lintelHeight > 0
    ? lintelWidth * lintelHeight * 0.000001
    : 0;
  // 门楣只归入一个包套项目：优先外包套，仅有内包套时归入内包套。
  const frontTrimArea = frontTrimBaseArea + (hasFrontOuter ? lintelArea : 0);
  const backTrimArea = backTrimBaseArea + (!hasFrontOuter && hasInnerTrim ? lintelArea : 0);
  const outerArea = outerWidth > 0 && outerHeight > 0
    ? outerWidth * outerHeight * 0.000001
    : 0;

  return {
    frameWidth,
    frameHeight,
    frameArea,
    hasFrontOuter,
    hasInnerTrim,
    frontOuterWidth,
    frontOuterHeight,
    backOuterWidth,
    backOuterHeight,
    outerWidth,
    outerHeight,
    outerArea,
    lintelArea,
    frontTrimArea,
    backTrimArea,
    trimArea: frontTrimArea + backTrimArea,
  };
}
