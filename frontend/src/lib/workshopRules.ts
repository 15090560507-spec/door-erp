import type { DoorFormData } from "./types";

type RuleData = Pick<DoorFormData, "sel_hys" | "sel_nk" | "has_outer" | "has_inner" | "overlap_front_lr" | "overlap_front_top" | "overlap_back_lr" | "overlap_back_top">;

function activeSides(data: RuleData) {
  const detachable = data.sel_hys.trim() === "可拆卸合页";
  return { front: detachable && data.sel_nk.includes("外开") && data.has_outer,
    back: detachable && (data.sel_nk === "内外开" || data.sel_nk.includes("内开")) && data.has_inner };
}

export function applyTrimRecommendations<T extends RuleData>(previous: T, next: T): T {
  const before = activeSides(previous), after = activeSides(next);
  return { ...next,
    ...(after.front && !before.front ? { overlap_front_lr: 10, overlap_front_top: 10 } : {}),
    ...(after.back && !before.back ? { overlap_back_lr: 10, overlap_back_top: 10 } : {}),
  };
}

export function trimRecommendationWarnings(data: RuleData): string[] {
  const active = activeSides(data), warnings: string[] = [];
  if (active.front && (data.overlap_front_lr !== 10 || data.overlap_front_top !== 10)) warnings.push("可拆卸合页＋外开：外门套左右压框、上压框建议为10mm，当前使用自定义值。");
  if (active.back && (data.overlap_back_lr !== 10 || data.overlap_back_top !== 10)) warnings.push("可拆卸合页＋内开：内门套左右压框、上压框建议为10mm，当前使用自定义值。");
  return warnings;
}

export function automaticWorkshopNotes(data: Pick<DoorFormData, "frame_assembly" | "installation_method" | "glass_spec">): string[] {
  return [data.frame_assembly || "框套一体", data.installation_method,
    data.glass_spec.trim() ? `玻璃规格=${data.glass_spec.trim()}` : ""].filter(Boolean);
}
