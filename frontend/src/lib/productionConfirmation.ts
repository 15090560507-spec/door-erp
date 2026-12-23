import { api } from "./api";

export type Skin = { material: string; thickness: string; surface: "直丝" | "乱丝" };
export type Leaf = Skin & { composition: string };
export type Handle = Skin & { style: string; projection: string };
export type ProductionDetails = {
  trim: Skin; frame: Skin;
  skeleton_type: "" | "折弯骨架" | "方管骨架"; skeleton_thickness: string;
  front: Leaf; back: Leaf; front_handle: Handle; back_handle: Handle;
  hinge_type: string; hinge_surface: "直丝" | "乱丝"; lock_core_height: number;
  reinforcement: string; notes: string;
};
export type Confirmation = {
  task: { id: string; customer: string; project: string; door_type: string; size: string };
  source_revision?: string;
  source_status?: "new" | "current" | "changed" | "unknown";
  document: { version: number; data: ProductionDetails; updated_at: string | null; updated_by: string | null };
};
export async function loadConfirmation(taskId: string, signal?: AbortSignal): Promise<Confirmation> {
  return (await api.get(`/production-confirmations/${encodeURIComponent(taskId)}`, { signal })).data;
}
export async function saveConfirmation(taskId: string, version: number, data: ProductionDetails, source_revision?: string): Promise<Confirmation> {
  return (await api.put(`/production-confirmations/${encodeURIComponent(taskId)}`, { version, data, source_revision })).data;
}
