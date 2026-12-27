import type { RenderReferenceRole, RenderReferenceUse } from "./renderApi";

export const RENDER_CATEGORIES = ["门扇款式", "拉手", "合页", "颜色", "门套款式", "花件"];
export const CHAT_CATEGORIES = [...RENDER_CATEGORIES, "纹理", "门框", "玻璃", "五金"];

// Some legacy texture swatches were saved under 颜色 or 其他.
export function chatReferenceUse(category: string, name: string): RenderReferenceUse {
  if (category && !["其他", "颜色", "纹理"].includes(category)) return "component";
  if (category === "纹理" || /纹理|乱纹|拉丝纹|纹路|texture/i.test(name)) return "door-texture";
  if (category === "颜色" || /色卡|色板|色样|号色|色块/.test(name)) return "door-color";
  return "component";
}

export function renderCategoryLabel(value: string): string {
  if (["门扇", "款式"].includes(value)) return "门扇款式";
  if (["包套", "门套"].includes(value)) return "门套款式";
  return value;
}

export function renderCategoryRole(value: string, colorTarget: RenderReferenceRole = "panel"): RenderReferenceRole {
  const category = renderCategoryLabel(value);
  if (["颜色", "纹理"].includes(category)) return colorTarget;
  if (category === "门扇款式") return "panel";
  if (["门套款式", "门头"].includes(category)) return "trim";
  if (category === "门框") return "frame";
  if (category === "玻璃") return "glass";
  return "hardware";
}
