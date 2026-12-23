"use client";

import { Suspense, cloneElement, useId, useCallback, useEffect, useRef, useState, type ReactNode, type ReactElement } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { ArrowLeft, FileCheck2, RefreshCw, Save } from "lucide-react";
import { useAuth } from "@/hooks/useAuth";
import { apiErrorMessage } from "@/lib/api";
import { registerNavigationGuard, requestAppNavigation } from "@/lib/navigationGuard";
import { loadConfirmation, saveConfirmation, type Confirmation, type ProductionDetails, type Skin } from "@/lib/productionConfirmation";

const inputClass = "w-full min-w-0 rounded-md border border-[#CFD3DA] bg-white px-3 py-2 text-sm text-[#22252A] focus:border-[#007AFF] focus:outline-none disabled:bg-[#F4F5F7]";
function Field({ label, children }: { label: string; children: ReactElement<{ id?: string }> }) {
  const id = useId();
  return <div className="grid min-w-0 content-start gap-1.5 text-sm text-[#555B65]"><label htmlFor={id}>{label}</label>{cloneElement(children, { id })}</div>;
}
function TextField({ label, value, onChange, list }: { label: string; value: string; onChange: (value: string) => void; list?: string }) {
  return <Field label={label}><input className={inputClass} value={value} maxLength={200} list={list} onChange={event => onChange(event.target.value)} /></Field>;
}
function SurfaceField({ label, value, onChange }: { label: string; value: Skin["surface"]; onChange: (value: Skin["surface"]) => void }) {
  return <Field label={label}><select className={inputClass} value={value} onChange={event => onChange(event.target.value as Skin["surface"])}>
    <option>直丝</option><option>乱丝</option>
  </select></Field>;
}
function Section({ title, children }: { title: string; children: ReactNode }) {
  return <section className="border-b border-[#E1E4E9] py-6 last:border-0">
    <h2 className="mb-4 text-lg font-semibold text-[#20242B]">{title}</h2>{children}
  </section>;
}

function Editor({ taskId }: { taskId: string }) {
  const router = useRouter();
  const { setModule } = useAuth();
  const [record, setRecord] = useState<Confirmation | null>(null);
  const [data, setData] = useState<ProductionDetails | null>(null);
  const [saved, setSaved] = useState("");
  const [height, setHeight] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const saveLock = useRef(false);
  const dirty = Boolean(data && (JSON.stringify(data) !== saved || height !== String(data.lock_core_height)));
  const state = useRef({ dirty, saving });
  useEffect(() => { state.current = { dirty, saving }; }, [dirty, saving]);
  const accept = useCallback((result: Confirmation) => {
    setRecord(result); setData(result.document.data);
    setHeight(String(result.document.data.lock_core_height)); setSaved(JSON.stringify(result.document.data));
  }, []);
  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true); setError(""); setStatus("");
    try { accept(await loadConfirmation(taskId, signal)); }
    catch (err) { if (!signal?.aborted) setError(apiErrorMessage(err, "生产确认单加载失败")); }
    finally { if (!signal?.aborted) setLoading(false); }
  }, [accept, taskId]);
  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(() => void load(controller.signal), 0);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [load]);
  useEffect(() => {
    const release = registerNavigationGuard(() => !state.current.saving && (!state.current.dirty || window.confirm("生产确认单尚未保存，确定离开并放弃修改吗？")));
    const beforeUnload = (event: BeforeUnloadEvent) => {
      if (state.current.dirty || state.current.saving) { event.preventDefault(); event.returnValue = ""; }
    };
    window.addEventListener("beforeunload", beforeUnload);
    return () => { release(); window.removeEventListener("beforeunload", beforeUnload); };
  }, []);
  const back = async () => {
    if (!(await requestAppNavigation())) return;
    setModule("图纸绘制");
    router.push(`/dashboard?taskId=${encodeURIComponent(taskId)}`);
  };
  const set = <K extends keyof ProductionDetails>(key: K, value: ProductionDetails[K]) => {
    setData(old => old && { ...old, [key]: value }); setStatus("");
  };
  const needsReview = record?.source_status === "changed" || record?.source_status === "unknown";
  const save = async () => {
    if (!data || !record || saveLock.current) return;
    const lockHeight = Number(height);
    if (!height.trim() || !Number.isFinite(lockHeight) || lockHeight <= 0 || lockHeight > 10000) {
      setError("锁芯离地高度须为大于0且不超过10000的毫米数值"); return;
    }
    if (needsReview && !window.confirm("已核对最新图纸和生产参数，按当前内容保存确认单吗？")) return;
    saveLock.current = true; setSaving(true); setError(""); setStatus("");
    try {
      const result = await saveConfirmation(taskId, record.document.version, { ...data, lock_core_height: lockHeight }, record.source_revision);
      accept(result); setStatus("生产确认单已保存");
    } catch (err) { setError(apiErrorMessage(err, "保存失败，当前填写内容已保留")); }
    finally { saveLock.current = false; setSaving(false); }
  };
  const skinFields = (key: "trim" | "frame" | "front" | "back", label: string) => data && <div className="min-w-0">
    <h3 className="mb-3 text-base font-semibold">{label}</h3>
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
      <TextField label={`${label}材质`} value={data[key].material} list="production-materials" onChange={material => set(key, { ...data[key], material })} />
      <TextField label={`${label}板材厚度(mm)`} value={data[key].thickness} onChange={thickness => set(key, { ...data[key], thickness })} />
      <SurfaceField label={`${label}表面`} value={data[key].surface} onChange={surface => set(key, { ...data[key], surface })} />
    </div>
    {(key === "front" || key === "back") && <div className="mt-3">
      <TextField label={`${label}板材构成`} value={data[key].composition} list="production-compositions" onChange={composition => set(key, { ...data[key], composition })} />
    </div>}
  </div>;
  return <main className="mx-auto w-full max-w-[1440px] px-4 py-6 sm:px-7">
    <header className="mb-5 flex flex-wrap items-center justify-between gap-4">
      <div><h1 className="flex items-center gap-2 text-2xl font-semibold"><FileCheck2 size={24} />生产确认单</h1>
        {record && <p className="mt-2 break-words text-sm text-[#626873]">{[record.task.customer, record.task.project, record.task.door_type, record.task.size].filter(Boolean).join(" · ")}</p>}
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="button" className="ui-button ui-button--secondary" disabled={saving} onClick={() => void back()}><ArrowLeft size={16} />返回图纸表单</button>
        <button type="button" className="ui-button ui-button--secondary" disabled={loading || saving} onClick={() => {
          if (!dirty || window.confirm("重新载入会放弃未保存的修改，是否继续？")) void load();
        }}><RefreshCw size={16} />重新载入</button>
        <button type="button" className="ui-button ui-button--primary" disabled={!data || loading || saving} onClick={() => void save()}><Save size={16} />{saving ? "保存中..." : "保存确认单"}</button>
      </div>
    </header>
    {error && <div role="alert" className="mb-4 border-l-4 border-[#CA3832] bg-[#FFF0EF] p-3 text-sm text-[#A12522]">{error}</div>}
    {status && <p role="status" className="mb-4 text-sm text-[#227142]">{status}</p>}
    {loading ? <p role="status" className="py-10 text-[#626873]">正在加载生产确认单...</p> : data && record ? <>
      <div className="flex flex-wrap justify-between gap-2 border-y border-[#DCE0E6] py-3 text-sm text-[#626873]">
        <span>关联图纸：{record.task.id}</span><span>{dirty ? "有未保存修改" : record.document.version ? `已保存 · 第${record.document.version}版` : "未保存"}</span>
        {record.document.updated_at && <span>更新：{new Date(record.document.updated_at).toLocaleString("zh-CN")}</span>}
      </div>
      {needsReview && <div role="alert" className="my-3 flex flex-wrap items-center justify-between gap-2 border-l-4 border-amber-500 bg-amber-50 p-3 text-sm text-amber-950">
        <span>{record.source_status === "changed" ? "关联图纸已修改" : "历史确认单未记录图纸版本"}，生产参数未自动覆盖，请核对后再保存。</span>
        <a className="font-medium underline" target="_blank" rel="noopener noreferrer" href={`/dashboard?taskId=${encodeURIComponent(taskId)}`}>查看当前图纸</a>
      </div>}
      <fieldset disabled={saving} className="min-w-0">
        <Section title="门套与门框"><div className="grid gap-6 xl:grid-cols-2">{skinFields("trim", "门套外皮")}{skinFields("frame", "门框外皮")}</div></Section>
        <Section title="骨架"><div className="grid max-w-2xl gap-3 sm:grid-cols-2">
          <Field label="骨架类型"><select className={inputClass} value={data.skeleton_type} onChange={event => set("skeleton_type", event.target.value as ProductionDetails["skeleton_type"])}>
            <option value="">未选择</option><option>折弯骨架</option><option>方管骨架</option>
          </select></Field>
          <TextField label="骨架厚度(mm)" value={data.skeleton_thickness} onChange={value => set("skeleton_thickness", value)} />
        </div></Section>
        <Section title="门扇板材与拼接"><div className="grid gap-6 xl:grid-cols-2">{skinFields("front", "正面门扇")}{skinFields("back", "反面门扇")}</div></Section>
        <Section title="拉手"><div className="grid gap-6 xl:grid-cols-2">
          {(["front_handle", "back_handle"] as const).map(key => {
            const label = key === "front_handle" ? "正面拉手" : "反面拉手";
            return <div key={key} className="min-w-0"><h3 className="mb-3 text-base font-semibold">{label}</h3>
              <div className="grid gap-3 sm:grid-cols-2">
                <TextField label={`${label}款式`} value={data[key].style} onChange={style => set(key, { ...data[key], style })} />
                <TextField label={`${label}材质`} list="production-materials" value={data[key].material} onChange={material => set(key, { ...data[key], material })} />
                <TextField label={`${label}厚度(mm)`} value={data[key].thickness} onChange={thickness => set(key, { ...data[key], thickness })} />
                <TextField label={`${label}突出高度(mm)`} value={data[key].projection} onChange={projection => set(key, { ...data[key], projection })} />
                <SurfaceField label={`${label}表面`} value={data[key].surface} onChange={surface => set(key, { ...data[key], surface })} />
              </div></div>;
          })}
        </div></Section>
        <Section title="合页与锁芯"><div className="grid gap-3 sm:grid-cols-3">
          <TextField label="合页类型" value={data.hinge_type} onChange={value => set("hinge_type", value)} />
          <SurfaceField label="合页表面" value={data.hinge_surface} onChange={value => set("hinge_surface", value)} />
          <Field label="锁芯离地高度(mm)"><input className={inputClass} type="number" min="1" max="10000" step="any" value={height} list="production-lock-heights" onChange={event => { setHeight(event.target.value); setStatus(""); }} /></Field>
        </div></Section>
        <Section title="加强板与加工要求"><div className="grid gap-4 lg:grid-cols-2">
          <Field label="加强板位置与要求"><textarea className={inputClass} rows={4} maxLength={4000} value={data.reinforcement} onChange={event => set("reinforcement", event.target.value)} /></Field>
          <Field label="补充生产备注"><textarea className={inputClass} rows={4} maxLength={4000} value={data.notes} onChange={event => set("notes", event.target.value)} /></Field>
        </div></Section>
      </fieldset>
      <footer className="flex justify-end border-t border-[#DCE0E6] py-4"><button type="button" className="ui-button ui-button--primary" disabled={saving} onClick={() => void save()}><Save size={16} />{saving ? "保存中..." : "保存确认单"}</button></footer>
      <datalist id="production-materials">{["不锈钢", "铜", "铝", "镀锌板", "钢"].map(value => <option key={value} value={value} />)}</datalist>
      <datalist id="production-compositions">{["大板", "两板拼接", "三板拼接", "四板拼接"].map(value => <option key={value} value={value} />)}</datalist>
      <datalist id="production-lock-heights"><option value="950" /><option value="1050" /><option value="1150" /></datalist>
    </> : null}
  </main>;
}

function AuthorizedPage() {
  const { user, loading } = useAuth();
  const search = useSearchParams();
  const taskId = search.get("taskId");
  if (loading) return <p className="p-6">加载中...</p>;
  if (user?.uid !== "A") return <p role="alert" className="p-6">仅账号A可访问生产确认单</p>;
  if (!taskId) return <p role="alert" className="p-6">缺少关联图纸，请从图纸表单打开生产确认单。</p>;
  return <Editor key={taskId} taskId={taskId} />;
}
export default function ProductionConfirmationPage() {
  return <Suspense fallback={<p className="p-6">加载中...</p>}><AuthorizedPage /></Suspense>;
}
