import type { DoorFormData } from "./types";

type RuleData = Pick<DoorFormData, "sel_hys" | "sel_nk" | "has_outer" | "has_inner" | "overlap_front_lr" | "overlap_front_top" | "overlap_back_lr" | "overlap_back_top" | "trim_auto_fields" | "trim_manual_fields">;

export function activeSides(data: RuleData) {
  const detachable = data.sel_hys.trim() === "可拆卸合页";
  return { front: detachable && data.sel_nk.includes("外开") && data.has_outer,
    back: detachable && (data.sel_nk === "内外开" || data.sel_nk.includes("内开")) && data.has_inner };
}

export function applyTrimRecommendations<T extends RuleData>(previous: T, next: T, editedField?: string): T {
  const before = activeSides(previous), after = activeSides(next);
  const result = { ...next };
  const automatic = new Set(previous.trim_auto_fields || []);
  const manual = new Set(previous.trim_manual_fields || []);
  for (const side of ["front", "back"] as const) {
    for (const field of [`overlap_${side}_lr`, `overlap_${side}_top`] as const) {
      // Keep provenance so a handwritten 10 is not reset on direction changes.
      if (previous[field] !== next[field] || editedField === field) { automatic.delete(field); manual.add(field); }
      if (after[side] && !before[side] && !manual.has(field)) {
        result[field] = 10;
        automatic.add(field);
      } else if (!after[side] && before[side] && automatic.has(field)) {
        result[field] = 20;
        automatic.delete(field);
      }
    }
  }
  if (automatic.size || previous.trim_auto_fields) result.trim_auto_fields = [...automatic];
  if (manual.size || previous.trim_manual_fields) result.trim_manual_fields = [...manual];
  return result;
}

export function trimRecommendationWarnings(data: RuleData): string[] {
  const active = activeSides(data), warnings: string[] = [];
  if (active.front && (data.overlap_front_lr !== 10 || data.overlap_front_top !== 10)) warnings.push("可拆卸合页＋外开：外门套左右压框、上压框建议为10mm，当前使用自定义值。");
  if (active.back && (data.overlap_back_lr !== 10 || data.overlap_back_top !== 10)) warnings.push("可拆卸合页＋内开：内门套左右压框、上压框建议为10mm，当前使用自定义值。");
  return warnings;
}

export function automaticWorkshopNotes(data: Pick<DoorFormData, "frame_assembly" | "installation_method" | "glass_spec">): string[] {
  return [data.frame_assembly, data.installation_method,
    data.glass_spec.trim() ? `玻璃规格=${data.glass_spec.trim()}` : ""].filter(Boolean);
}
