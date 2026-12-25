"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, ClipboardCheck, Mic, Sparkles, Undo2 } from "lucide-react";
import { api } from "@/lib/api";
import { inspectDoor } from "@/lib/doorChecks";
import { DEFAULT_FORM_DATA, type DoorFormData } from "@/lib/types";
import IntakeAudio from "./IntakeAudio";

type Key = keyof DoorFormData;
type Candidate = { key: Key; value: string | number | boolean; label: string; quote: string };
type Result = { fields: Candidate[]; questions: string[] };
type Change = { before: DoorFormData; after: DoorFormData; keys: Key[] };
type Props = {
  data: DoorFormData;
  prepare: (fields: Partial<DoorFormData>) => DoorFormData;
  onChange: (data: DoorFormData) => void;
};

function display(value: unknown) {
  if (typeof value === "boolean") return value ? "是" : "否";
  return String(value ?? "") || "未填";
}

export default function DoorIntake({ data, prepare, onChange }: Props) {
  const root = useRef<HTMLElement>(null);
  const [open, setOpen] = useState(false);
  const [audio, setAudio] = useState(false);
  const [conversation, setConversation] = useState(false);
  const [text, setText] = useState("");
  const [audioBusy, setAudioBusy] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [review, setReview] = useState<Result | null>(null);
  const [excluded, setExcluded] = useState<Key[]>([]);
  const [checked, setChecked] = useState(false);
  const [change, setChange] = useState<Change | null>(null);
  const [questions, setQuestions] = useState<string[]>([]);
  const [notice, setNotice] = useState("");
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  const issues = useMemo(() => checked ? inspectDoor(data) : [], [checked, data]);
  const fields = review?.fields.filter(f => !excluded.includes(f.key)) ?? [];
  const patch: Partial<DoorFormData> = Object.fromEntries(fields.map(f => [f.key, f.value]));
  const proposed = fields.length ? prepare(patch) : data;
  const changed = (Object.keys(proposed) as Key[]).filter(k => proposed[k] !== data[k] && !k.startsWith("trim_auto") && !k.startsWith("trim_manual"));
  const linked = changed.filter(key => !Object.hasOwn(patch, key));
  const reviewIssues = review ? inspectDoor(proposed).filter(issue => changed.includes(issue.key)) : [];
  const defaults = review && !proposed.use_light_size
    ? (["dw", "dh"] as const).filter(k => proposed[k] === DEFAULT_FORM_DATA[k] && patch[k] === undefined)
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
      if (mark && field.dataset.check !== mark) field.dataset.check = mark;
      if (!mark) delete field.dataset.check;
    });
  }, [data, issues, change]);

  function edit(value: string) {
    setText(value);
    setReview(null);
    setError("");
    setNotice("");
  }

  async function extract() {
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setError("");
    setReview(null);
    try {
      const response = await api.post<Result>("/door-intake/extract", { text, conversation },
        { timeout: 115000, signal: controller.signal });
      if (controller.signal.aborted) return;
      setReview(response.data);
      setExcluded([]);
    } catch (err) {
      setError((err as {userMessage?:string}).userMessage || "整理失败，请重试");
    } finally { setBusy(false); }
  }

  function apply() {
    if (!changed.length || conflicts.length) return;
    setChange({ before: data, after: proposed, keys: changed });
    onChange(proposed);
    setNotice("已填入 " + changed.length + " 项");
    setQuestions(review?.questions ?? []);
    setChecked(true);
    setReview(null);
    setText("");
    setOpen(false);
  }

  function undo() {
    if (!change) return;
    const restored = { ...data };
    // Never replace manual edits made after applying a suggestion.
    for (const key of Object.keys(change.after) as Key[]) {
      if (change.before[key] !== change.after[key] && data[key] === change.after[key]) {
        Object.assign(restored, { [key]: change.before[key] });
      }
    }
    onChange(restored);
    setChange(null);
    setQuestions([]);
    setNotice("已撤销上次填入");
  }

  return <section ref={root} className="col-span-full min-w-0 border-y border-blue-100 bg-white px-4 py-3 text-sm" aria-label="AI 辅助开单">
    <div className="flex flex-wrap items-center gap-2">
      <button type="button" className="ui-button ui-button--primary" disabled={audioBusy || busy} aria-expanded={open} onClick={() => setOpen(!open)}>
        <Sparkles size={16}/>AI 开单<ChevronDown size={15} className={open ? "rotate-180" : ""}/>
      </button>
      <button type="button" className="ui-button ui-button--secondary" onClick={() => { setOpen(true); setAudio(true); }}>
        <Mic size={16}/>语音录入
      </button>
      <button type="button" className="ui-button ui-button--secondary" onClick={() => setChecked(!checked)} aria-pressed={checked}>
        <ClipboardCheck size={16}/>{checked ? "收起检查" : "检查表单"}
      </button>
      {change && <button type="button" className="ui-button ui-button--secondary" onClick={undo}><Undo2 size={15}/>撤销填入</button>}
      {notice && <span role="status" className="text-xs text-blue-700">{notice}</span>}
    </div>
    <div hidden={!open} className="mt-3 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="inline-flex rounded-md bg-zinc-100 p-1">
          {["个人口述", "客户对话"].map((name, index) => <button type="button" key={name} disabled={busy || audioBusy}
            aria-pressed={conversation === !!index} className="rounded px-3 py-1 aria-pressed:bg-white aria-pressed:text-blue-700 aria-pressed:shadow-sm"
            onClick={() => { setConversation(!!index); setReview(null); }}>{name}</button>)}
        </div>
        <span className="text-xs text-zinc-500">整理时仅发送下方文字至报价 AI 服务</span>
      </div>
      {audio && <IntakeAudio onBusy={setAudioBusy} disabled={busy} onText={t => edit([text.trim(), t].filter(Boolean).join("\n"))}/>}
      <textarea value={text} disabled={busy || audioBusy} aria-label="开单原文" rows={3} className="w-full rounded-md border border-zinc-300 p-3"
        placeholder={conversation ? "粘贴双方对话，保留最终确认的参数…" : "例如：杭州张老板，对开门，宽1800高2400，右外开，外包套160，工字形包套…"}
        onChange={e => edit(e.target.value)}/>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className="ui-button ui-button--primary" disabled={busy || audioBusy || !text.trim() || text.length > 24000} onClick={extract}>
          <Sparkles size={16}/>{busy ? "整理中…" : "整理参数"}
        </button>
        <button type="button" disabled={busy || audioBusy} className="text-zinc-600" onClick={() => edit("")}>清空原文</button>
        {text.length > 24000 && <span role="alert">超过 24000 字，请分段整理</span>}
        {error && <span role="alert" className="text-red-700">{error}</span>}
      </div>
      {review && <div className="space-y-2">
        {review.fields.map(f => <label key={f.key} className="flex cursor-pointer flex-wrap items-center gap-x-3 gap-y-1 border-b border-zinc-100 py-2">
          <input type="checkbox" checked={!excluded.includes(f.key)}
            onChange={e => setExcluded(e.target.checked ? excluded.filter(k => k !== f.key) : [...excluded, f.key])}/>
          <span className="w-32">{f.label}</span>
          <span className="break-all text-zinc-500">{display(data[f.key])} → <strong className="text-blue-700">{display(f.value)}</strong></span>
          <span className="min-w-0 break-all text-xs text-zinc-500">“{f.quote}”</span>
        </label>)}
        {linked.length > 0 && <p className="text-xs text-blue-800">联动调整：{linked.map(k => (linkedLabels[k] || k) + " " + display(proposed[k])).join("、")}</p>}
        {defaults.length > 0 && <p className="text-amber-800">请核对未选取的默认尺寸：{defaults.map(k => (k === "dw" ? "总宽 " : "总高 ") + proposed[k] + " mm").join("、")}</p>}
        {reviewIssues.map(i => <p key={i.message} className={i.warning ? "text-amber-800" : "text-red-700"}>{i.message}</p>)}
        {conflicts.map(message => <p key={message} role="alert" className="text-red-700">{message}</p>)}
        {!!review.fields.length && <button type="button" className="ui-button ui-button--primary" disabled={audioBusy || !!conflicts.length || !changed.length}
          onClick={apply}>{changed.length ? "确认填入 " + changed.length + " 项" : "无待填入的改动"}</button>}
      </div>}
    </div>
    {(open && review ? review.questions : questions).map((q, i) => <p key={i} className="mt-2 break-words text-amber-800">待确认：{q}</p>)}
    {checked && <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-2 text-[13px]">
      <strong>{issues.length ? issues.length + " 项待核对" : "未发现必填缺项或规则异常"}</strong>
      {issues.map((i, index) => <button type="button" key={index} className={i.warning ? "text-amber-800 hover:underline" : "text-red-700 hover:underline"}
        onClick={() => locate(i.key)}>{i.message}</button>)}
    </div>}
  </section>;
}

const linkedLabels: Partial<Record<Key, string>> = {
  fw_left_str:"左框",fw_right_str:"右框",fw_top_str:"上框",th_str:"下框",threshold_type:"下槛方案",
  overlap_front_lr:"外左右压框",overlap_front_top:"外上压框",overlap_back_lr:"内左右压框",overlap_back_top:"内上压框",
  has_outer_portal:"外门头门柱",has_outer_portal2:"外门头门柱2",has_outer_landscape:"一门一景",use_light_size:"见光录入",
  sel_nk:"内外开向",sel_kx:"左右开向",door_type:"门型",has_dj:"吊脚",dj_height:"吊脚高度",sel_hys:"开启机构",
  left_gap:"左缝",right_gap:"右缝",top_gap:"上缝",bottom_gap:"下缝",middle_gap:"中缝",has_pillar:"立柱",sliding_overlap:"平移门重叠尺寸"
};
