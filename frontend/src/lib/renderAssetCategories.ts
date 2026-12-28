import type { RenderReferenceRole, RenderReferenceUse } from "./renderApi";
import type { DoorFormData } from "./types";

export const RENDER_CATEGORIES = ["门扇款式", "拉手", "合页", "颜色", "门套款式", "花件"];
export const CHAT_CATEGORIES = [...RENDER_CATEGORIES, "圆盘造型", "造型线条", "纹理", "门框", "玻璃", "五金", "锁具"];
export const decorationKinds = {disc:"圆盘造型", ornament:"花件", molding:"造型线条"};
export function isDecoration(use: string): use is keyof typeof decorationKinds {
  return Object.hasOwn(decorationKinds, use);
}

// Some legacy texture swatches were saved under 颜色 or 其他.
export function chatReferenceUse(category: string, name: string): RenderReferenceUse {
  if (category === "定位图" || (!category && /定位图|定位线稿/.test(name))) return "locator";
  if (category === "圆盘造型") return "disc";
  if (category === "造型线条") return "molding";
  if (category === "花件" || category === "花枝") return /圆盘|盘龙/.test(name) ? "disc" : "ornament";
  if (category && !["其他", "颜色", "纹理"].includes(category)) return "component";
  if (category === "纹理" || /纹理|乱纹|拉丝纹|纹路|texture/i.test(name)) return "door-texture";
  if (category === "颜色" || /色卡|色板|色样|号色|色块/.test(name)) return "door-color";
  if (!/拉手|把手|合页|锁具|门扇|门板|整门/.test(name)) {
    if (/圆盘|盘龙/.test(name)) return "disc";
    if (/花枝|花件|雕花/.test(name)) return "ornament";
    if (/造型线|线条造型|线脚|装饰线/.test(name)) return "molding";
  }
  return "component";
}

export function chatReference(category: string, name: string) {
  let use = chatReferenceUse(category, name);
  let role: RenderReferenceRole = "panel";
  if (use === "component" && category && category !== "其他") role = renderCategoryRole(category);
  else if (use === "component" || isDecoration(use)) {
    if (/拉手|把手|锁具|合页/.test(name) && !isDecoration(use)) role = "hardware";
    else if (/门套|包套|门头|门柱/.test(name)) role = "trim";
    else if (/门框/.test(name)) role = "frame";
    else if (/玻璃/.test(name)) role = "glass";
    else if (use==="component" && !/门扇|门板|铜门|整门/.test(name)) use = "auto";
  }
  return {use,role};
}

// Match the CAD generator's front/back and main/child inheritance. A null
// center is computed by CAD from the handle; don't substitute a fixed height.
export function drawingDesign(p: Partial<DoorFormData>, side:"front"|"back") {
  const back = side==="back";
  const parts = [back ? "背面" : "正面"];
  if (p.dw && p.dh) parts.push("门框宽高"+p.dw+"×"+p.dh+"mm");
  const child = ["子母门","四开门","两定两开"].includes(p.door_type || "");
  for (const small of child ? [false,true] : [false]) {
    const separate = back && (small ? p.child_back_same_as_front : p.back_panel_same_as_front)===false;
    const prefix = (small ? "child_" : "") + (separate ? "back_" : "");
    const field = (key:string) => p[(prefix+key) as keyof DoorFormData];
    const style = field("door_panel_style");
    if (!style || style==="无造型") continue;
    const label = small ? "小扇" : child ? "主扇" : "门扇";
    parts.push(label+style);
    if (style!=="圆盘造型") continue;
    const radius = Number(field("panel_disc_radius"));
    const center = Number(field("panel_disc_center_height"));
    const shape = field("panel_disc_style");
    if (shape && shape!=="圆形") parts.push(String(shape));
    if (radius>0) parts.push("圆盘直径"+radius*2+"mm");
    parts.push(center>0 ? "圆心高度"+center+"mm" : "圆心依线稿");
  }
  return parts.join("，");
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
