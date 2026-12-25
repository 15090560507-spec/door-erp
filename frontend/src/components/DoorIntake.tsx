"use client";

import { useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import { Sparkles } from "lucide-react";
import { inspectDoor } from "@/lib/doorChecks";
import { DEFAULT_FORM_DATA, type DoorFormData } from "@/lib/types";
import DoorChat from "./DoorChat";
import { PhotoList, type ReferenceEditor } from "./DoorReferences";

type Key = keyof DoorFormData;
type Candidate = { key: Key; value: string | number | boolean; label: string; quote: string; image?: number; turn?: number };
export type IntakeResult = { fields: Candidate[]; questions: string[]; reply?: string };
export type IntakeSource = {
  checksRef: React.Ref<() => void>;
  text: string;
  onTextChange: (text: string) => void;
  references: ReferenceEditor;
};
type Props = IntakeSource & {
  data: DoorFormData;
  prepare: (fields: Partial<DoorFormData>) => DoorFormData;
  onChange: (data: DoorFormData) => void;
};

function display(value: unknown) {
  if (typeof value === "boolean") return value ? "是" : "否";
  return String(value ?? "") || "未填";
}

export default function DoorIntake({ checksRef, data, prepare, onChange, text, onTextChange, references }: Props) {
  const root = useRef<HTMLElement>(null);
  const [busy, setBusy] = useState(false);
  const [review, setReview] = useState<IntakeResult | null>(null);
  const [confirmed, setConfirmed] = useState<Partial<DoorFormData>>({});
  const [excluded, setExcluded] = useState<Key[]>([]);
  const [checked, setChecked] = useState(false);
  useImperativeHandle(checksRef, () => () => setChecked(true), []);
  const [change, setChange] = useState<{ after: DoorFormData; keys: Key[] } | null>(null);
  const [notice, setNotice] = useState("");

  const issues = useMemo(() => checked ? inspectDoor(data) : [], [checked, data]);
  const fields = review?.fields.filter(f => !excluded.includes(f.key)) ?? [];
  const patch: Partial<DoorFormData> = Object.fromEntries(fields.map(f => [f.key, f.value]));
  const proposed = fields.length ? prepare(patch) : data;
  const changed = (Object.keys(proposed) as Key[]).filter(k => proposed[k] !== data[k] && !k.startsWith("trim_auto") && !k.startsWith("trim_manual"));
  const linked = changed.filter(key => !Object.hasOwn(patch, key));
  const proposedIssues = inspectDoor(proposed);
  const reviewIssues = review ? proposedIssues.filter(issue => changed.includes(issue.key)) : [];
  const defaults = !proposed.use_light_size
    ? (["dw", "dh"] as const).filter(k => proposed[k] === DEFAULT_FORM_DATA[k] && patch[k] === undefined && confirmed[k] !== proposed[k])
    : [];
  const conflicts: string[] = [];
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

  function locate(key: Key) {
    const field = root.current?.parentElement?.querySelector<HTMLElement>(`[data-door-field="${key}"]`);
    field?.scrollIntoView({ block: "center", behavior: "smooth" });
    (field?.matches("input, select") ? field : field?.querySelector("input"))?.focus({ preventScroll: true });
  }

  useEffect(() => {
    const form = root.current?.parentElement;
    if (!form) return;
    const marks = new Map<Key, string>();
    for (const key of change?.keys ?? []) {
      if (data[key] === change?.after[key]) marks.set(key, "filled");
    }
    for (const issue of issues) marks.set(issue.key, issue.warning ? "warn" : "error");
    form.querySelectorAll<HTMLElement>("[data-door-field]").forEach(field => {
      const mark = marks.get(field.dataset.doorField as Key);
      if (mark === "error") field.setAttribute("aria-invalid", "true");
      else field.removeAttribute("aria-invalid");
      if (mark && field.dataset.check !== mark) field.dataset.check = mark;
      if (!mark) delete field.dataset.check;
    });
  }, [data, issues, change]);

  const known = Object.fromEntries(Object.entries(confirmed).filter(([key, value]) => data[key as Key] === value));
  const missing = proposedIssues.find(i => !i.warning);
  const defaultType = proposed.door_type === DEFAULT_FORM_DATA.door_type && !patch.door_type && !known.door_type;
  const question = conflicts[0] || review?.questions[0] || reviewIssues.find(i => !i.warning)?.message ||
    (defaults.length ? "门框" + defaults.map(k => k === "dw" ? "总宽" : "高度").join("和") + "是多少毫米？" :
      missing?.key === "dhdw" ? "这单的订货单位或客户怎么称呼？" :
      defaultType ? "门型是单门、对开门，还是其他类型？" :
      missing ? (followUps[missing.key] || "还需核对：" + missing.message + "。可以补充一下吗？") :
      changed.length ? "必填项已齐，请核对后确认填入。" : "表单必填项已齐，还有要调整的吗？");

  function merge(result: IntakeResult, turn: number) {
    const merged = new Map(review?.fields.map(f => [f.key, f]));
    for (const field of result.fields) merged.set(field.key, { ...field, turn });
    setReview({ ...result, fields: Array.from(merged.values()) });
    setExcluded(excluded.filter(key => !result.fields.some(f => f.key === key)));
    setNotice("");
  }

  function apply() {
    if (!fields.length || conflicts.length) return;
    setChange({ after: proposed, keys: changed });
    onChange(proposed);
    setNotice(changed.length ? "已填入 " + changed.length + " 项" : "已确认与表单一致");
    setConfirmed({ ...known, ...patch });
    setChecked(true);
    setReview(review?.questions.length ? { fields: [], questions: review.questions } : null);
  }

  return <section ref={root} className="col-span-full min-w-0 text-sm" aria-label="自动识别">
    <div className="min-w-0">
      <div className="door-form-section min-w-0 space-y-3">
        <div className="door-form-section__title flex flex-wrap items-center gap-2">
          <h4 className="flex items-center gap-2"><Sparkles size={17} className="text-blue-600"/>自动识别</h4>
          {notice && <span role="status" className="text-xs font-normal text-blue-700">{notice}</span>}
        </div>
        <DoorChat editor={references} text={text} onTextChange={onTextChange} question={question} known={{ ...known, ...patch }}
          busy={busy} setBusy={setBusy} onResult={merge}
          onReset={() => { setReview(null); setExcluded([]); setNotice(""); setConfirmed({}); }}/>
        {!!review?.fields.length && <div className="space-y-2">
          <div className="max-h-52 overflow-y-auto">
          {review.fields.map(f => <label key={f.key} className="flex cursor-pointer flex-wrap items-center gap-x-3 gap-y-1 border-b border-zinc-100 py-2">
            <input type="checkbox" disabled={busy} checked={!excluded.includes(f.key)}
              onChange={e => setExcluded(e.target.checked ? excluded.filter(k => k !== f.key) : [...excluded, f.key])}/>
            <span className="w-28">{f.label}</span>
            <span className="break-all text-zinc-500">{display(data[f.key])} → <strong className="text-blue-700">{display(f.value)}</strong></span>
            <span className="min-w-0 break-all text-xs text-zinc-500">{f.image && <strong className="text-amber-800">第 {f.turn} 轮图 {f.image} · 请核对 </strong>}“{f.quote}”</span>
          </label>)}
          </div>
          {linked.length > 0 && <p className="text-xs text-blue-800">联动调整：{linked.map(k => (linkedLabels[k] || k) + " " + display(proposed[k])).join("、")}</p>}
          {defaults.length > 0 && <p className="text-amber-800">请核对未选取的默认尺寸：{defaults.map(k => (k === "dw" ? "总宽 " : "总高 ") + proposed[k] + " mm").join("、")}</p>}
          {reviewIssues.map(i => <p key={i.message} className={i.warning ? "text-amber-800" : "text-red-700"}>{i.message}</p>)}
          {conflicts.map(message => <p key={message} role="alert" className="text-red-700">{message}</p>)}
          <button type="button" className="ui-button ui-button--primary" disabled={busy || !!conflicts.length || !fields.length}
            onClick={apply}>{changed.length ? "确认填入 " + changed.length + " 项" : fields.length ? "确认与表单一致" : "未选择参数"}</button>
        </div>}
      </div>
      {references.photos.some(p => p.part === "other") && <details className="mt-2">
        <summary className="cursor-pointer text-blue-700">通用参考图（{references.photos.filter(p => p.part === "other").length}）</summary>
        <PhotoList editor={references} part="other"/>
      </details>}
    </div>
    {checked && <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-2 text-[13px]">
      <strong>{issues.length ? issues.length + " 项待核对" : "未发现必填缺项或规则异常"}</strong>
      {issues.map((i, index) => <button type="button" key={index} className={i.warning ? "text-amber-800 hover:underline" : "text-red-700 hover:underline"}
        onClick={() => locate(i.key)}>{i.message}</button>)}
    </div>}
  </section>;
}

const followUps: Partial<Record<Key, string>> = {
  ys: "门要做什么颜色？",
  sl: "这种规格一共需要几樘？",
  mshd: "门扇厚度是多少毫米？",
  sel_kx: "门是左开还是右开？",
  sel_nk: "是向内开还是向外开？",
  zmks: "正面做什么款式？",
  fmks: "反面做什么款式？",
  fingerprint_lock: "需要指纹锁吗？需要的话，请给我型号。",
};

const linkedLabels: Partial<Record<Key, string>> = {
  fw_left_str:"左框",fw_right_str:"右框",fw_top_str:"上框",th_str:"下框",threshold_type:"下槛方案",
  overlap_front_lr:"外左右压框",overlap_front_top:"外上压框",overlap_back_lr:"内左右压框",overlap_back_top:"内上压框",
  has_outer_portal:"外门头门柱",has_outer_portal2:"外门头门柱2",has_outer_landscape:"一门一景",use_light_size:"见光录入",
  sel_nk:"内外开向",sel_kx:"左右开向",door_type:"门型",has_dj:"吊脚",dj_height:"吊脚高度",sel_hys:"开启机构",
  left_gap:"左缝",right_gap:"右缝",top_gap:"上缝",bottom_gap:"下缝",middle_gap:"中缝",has_pillar:"立柱",sliding_overlap:"平移门重叠尺寸"
};
