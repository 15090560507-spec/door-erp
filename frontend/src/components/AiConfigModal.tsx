"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { ListFilter, X } from "lucide-react";
import { updateAiConfig } from "@/lib/quoteApi";
import type { AiConfig } from "@/lib/quoteTypes";
import { createRenderModelConfig, discoverRenderModels, updateRenderModelConfig, type CatalogModel, type RenderModelConfig } from "@/lib/renderApi";

export type ModelEditor =
  | { kind: "chat" | "vision" | "speech" | "weixin"; config: AiConfig }
  | { kind: "image"; config?: RenderModelConfig };

interface Props {
  editor: ModelEditor;
  onClose: () => void;
  onAiSaved: (config: AiConfig) => void;
  onImageSaved: (config: RenderModelConfig) => void;
}

const field = "mt-1 block w-full rounded-md border border-zinc-300 px-3 py-2 text-sm font-normal text-zinc-900 focus:border-blue-600 focus:outline-blue-600";

const asrUrl = "https://api.deepseek.com/v1/tools/asr";
export const deepSeek = (url?: string) => ["https://api.deepseek.com", "https://api.deepseek.com/v1"].includes(url?.trim().replace(/\/+$/, "") || "");

function KeyField({ saved, canCopy }: { saved?: boolean; canCopy?: boolean }) {
  const [copy, setCopy] = useState(false);
  return <>
    {canCopy && <label className="flex items-center gap-2">
      <input type="checkbox" name="copyKey" checked={copy} onChange={e => setCopy(e.target.checked)} />
      复制当前 DeepSeek 对话密钥
    </label>}
    {(!canCopy || !copy) && <label>API Key
      <input name="apiKey" type="password" autoComplete="new-password" className={field}
        placeholder={saved ? "密钥已保存，留空不修改" : "填写 API Key"} />
    </label>}
  </>;
}

function ModelField({ main, label, value, set, models }: {
  main?: boolean; label: string; value: string; set: (name: string) => void; models: CatalogModel[];
}) {
  const name = main ? "responseModel" : "model";
  return <div className="min-w-0">
    <label htmlFor={name}>{label}</label>
    <div className="flex flex-wrap gap-x-2">
      <input id={name} name={name} required pattern=".*\S.*" className={field + " min-w-0 flex-1 basis-48"}
        value={value} onChange={e => set(e.target.value)} placeholder="输入模型 ID" />
      {!!models.length && <select aria-label={label + "列表"} value="" className={field + " min-w-0 flex-1 basis-40"}
        onChange={e => set(e.target.value)}>
        <option value="" disabled>选择模型（{models.length}）</option>
        {models.map(item => <option key={item.id} value={item.id}>{item.id}</option>)}
      </select>}
    </div>
  </div>;
}

export default function AiConfigModal({ editor, onClose, onAiSaved, onImageSaved }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const image = editor.kind === "image" ? editor.config : undefined;
  const [apiType, setApiType] = useState(image?.apiType || "openai_images_edits");
  const [endpoint, setEndpoint] = useState(image?.endpoint || "/images/edits");
  const [provider, setProvider] = useState(image?.provider || "image2_proxy");
  const [modelId, setModelId] = useState(image?.model ?? "image2");
  const [main, setMain] = useState(image?.responseModel || "");
  const responses = apiType === "openai_responses";
  const [catalog, setCatalog] = useState<CatalogModel[]>();
  const [loading, setLoading] = useState(false);
  const revision = useRef(0);
  const selected = catalog?.find(m => m.id === (responses ? main : modelId === "image2" ? "gpt-image-2" : modelId));
  const declared = selected?.endpoints || [];
  const path = endpoint.replace(/^\/v1\//, "/");
  const ai = editor.kind === "image" ? undefined : editor.config;
  const vision = editor.kind === "vision";
  const weixin = editor.kind === "weixin";
  const [custom, setCustom] = useState(ai?.weixinMode === "custom");
  const [base, setBase] = useState(weixin ? ai?.weixinBaseUrl || ai?.baseUrl || ""
    : vision ? ai?.visionBaseUrl || "https://api.deepseek.com" : editor.config?.baseUrl || "");
  const wxDeepSeek = deepSeek(custom ? base : ai?.baseUrl);
  const [asr, setAsr] = useState(!ai?.speechUrl || ai.speechUrl === asrUrl);
  const canCopy = ai?.hasApiKey && deepSeek(ai.baseUrl);
  const title = weixin ? "微信助手" : editor.kind === "chat" ? "ERP 对话" : vision ? "图片理解" : editor.kind === "speech" ? "语音输入"
    : image ? "编辑生图模型" : "新增生图模型";

  useEffect(() => {
    const node = dialog.current!;
    node.showModal();
    return () => node.close();
  }, []);

  async function discover(form: HTMLFormElement) {
    const id = ++revision.current;
    setLoading(true);
    setError("");
    setCatalog(undefined);
    try {
      const result = await discoverRenderModels(base.trim(), String(new FormData(form).get("apiKey") || "").trim(), image?.id);
      if (id === revision.current) setCatalog(result);
    } catch (err) {
      if (id === revision.current) setError((err as { userMessage?: string }).userMessage || "模型列表不可用，可手动填写");
    } finally {
      setLoading(false);
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    const data = new FormData(event.currentTarget);
    const value = (name: string) => String(data.get(name) ?? "").trim();
    const apiKey = value("apiKey");
    const model = value("model");
    const baseUrl = value("baseUrl");
    setError("");
    setSaving(true);
    try {
      if (editor.kind === "image") {
        const input = {
          name: value("name"), provider: value("provider"), baseUrl, apiKey, model,
          endpoint: endpoint.trim(), apiType, responseModel: responses ? main.trim() : "",
        };
        const saved = image ? await updateRenderModelConfig(image.id, input)
          : await createRenderModelConfig({ ...input, defaultSize: "original", timeoutSeconds: 180, enabled: true });
        onImageSaved(saved);
      } else {
        const copy = data.has("copyKey");
        const patch: Partial<AiConfig> = weixin
          ? { weixinMode: custom ? "custom" : "inherit",
              weixinThinking: wxDeepSeek ? value("thinking") as AiConfig["weixinThinking"] : "auto",
              ...(custom ? { weixinBaseUrl: baseUrl, weixinEndpointPath: value("endpointPath"),
                weixinModel: model, weixinKey: apiKey, weixinUseChatKey: copy } : {}) }
          : editor.kind === "speech"
          ? { speechUrl: baseUrl, speechKey: apiKey, speechModel: model, speechUseChatKey: copy }
          : vision ? { visionBaseUrl: baseUrl, visionKey: apiKey, visionModel: model,
              visionEndpointPath: value("endpointPath"), visionUseChatKey: copy, prompt: String(data.get("prompt") ?? "") }
          : { baseUrl, apiKey, model, endpointPath: value("endpointPath") };
        onAiSaved(await updateAiConfig(patch));
      }
      onClose();
    } catch (err) {
      setError((err as { userMessage?: string }).userMessage || "保存失败，请检查配置后重试");
      setSaving(false);
    }
  }

  return (
    <dialog ref={dialog} aria-labelledby="model-editor-title" className="m-auto w-[min(560px,94%)] rounded-lg backdrop:bg-black/40"
      onCancel={e => { e.preventDefault(); if (!saving) onClose(); }}>
      <form className="ui-dialog" onSubmit={save} onChange={e => {
        if (["apiKey", "baseUrl", "provider"].includes(e.target.name)) {
          revision.current++;
          setCatalog(undefined);
          setError("");
        }
      }}>
        <div className="ui-dialog__header">
          <h2 id="model-editor-title" className="ui-dialog__title">{title}</h2>
          <button type="button" className="ui-dialog__close" aria-label="关闭" disabled={saving} onClick={onClose}><X size={18} /></button>
        </div>
        <div className="ui-dialog__body">
          <fieldset disabled={saving} className="grid min-w-0 gap-4 text-[13px] font-medium text-zinc-700">
            {weixin ? <>
              <label>对话服务<select className={field} value={custom ? "custom" : "inherit"}
                onChange={e => setCustom(e.target.value === "custom")}>
                <option value="inherit">跟随 ERP 对话 · {ai?.model || "未配置"}</option>
                <option value="custom">独立配置</option>
              </select></label>
              {custom && <>
                <label>Base URL<input type="url" required name="baseUrl" className={field} value={base} onChange={e => setBase(e.target.value)} /></label>
                <label>接口路径<input name="endpointPath" className={field} defaultValue={ai?.weixinEndpointPath || ai?.endpointPath || "/chat/completions"} /></label>
                <label>模型名<input name="model" required pattern=".*\S.*" className={field} defaultValue={ai?.weixinModel || ai?.model} /></label>
                <KeyField saved={ai?.hasWeixinKey} canCopy={wxDeepSeek && canCopy} />
              </>}
              {wxDeepSeek && <label>思考模式<select name="thinking" className={field} defaultValue={ai?.weixinThinking || "auto"}>
                <option value="auto">服务商默认</option>
                <option value="enabled">开启</option>
                <option value="disabled">关闭</option>
              </select></label>}
            </> : editor.kind === "speech" ? <>
              <label>语音服务<select className={field} value={asr ? "deepseek" : "custom"} onChange={e => setAsr(e.target.value === "deepseek")}>
                <option value="deepseek">DeepSeek ASR · 每段最多 120 秒</option>
                <option value="custom">兼容音频转写接口</option>
              </select></label>
              <label>转写接口完整地址<input key={String(asr)} type="url" required readOnly={asr} name="baseUrl" className={field}
                defaultValue={asr ? asrUrl : ai?.speechUrl === asrUrl ? "" : ai?.speechUrl} placeholder="https://…/v1/audio/transcriptions" /></label>
              {asr ? <input type="hidden" name="model" value="deepseek-asr" /> :
                <label>转写模型名<input required name="model" className={field} defaultValue={ai?.speechUrl === asrUrl ? "" : ai?.speechModel} /></label>}
              <KeyField saved={ai?.hasSpeechKey} canCopy={asr && canCopy} />
            </> : <>
              {editor.kind === "image" && <>
                <label>配置名称<input required pattern=".*\S.*" name="name" className={field} defaultValue={image?.name} /></label>
                <label>服务商<select name="provider" className={field} value={provider} onChange={e => {
                  setProvider(e.target.value);
                  if (e.target.value === "volcengine_ark") {
                    setApiType("ark_images_generations");
                    setEndpoint("/images/generations");
                  } else if (apiType === "ark_images_generations") {
                    setApiType("openai_images_edits");
                    setEndpoint("/images/edits");
                  }
                }}>
                  <option value="image2_proxy">Image2 中转站</option>
                  <option value="openai_compatible">OpenAI 兼容</option>
                  <option value="volcengine_ark">火山方舟</option>
                </select></label>
                <label>接口类型<select className={field} value={apiType} onChange={event => {
                  const type = event.target.value;
                  setApiType(type);
                  if (type === "openai_responses") {
                    setEndpoint("/responses");
                    if (modelId === "image2") setModelId("");
                  } else setEndpoint(type === "openai_images_edits" ? "/images/edits" : "/images/generations");
                  if (type === "ark_images_generations") setProvider("volcengine_ark");
                  else if (provider === "volcengine_ark") setProvider("openai_compatible");
                  setError("");
                }}>
                  <option value="openai_images_edits">OpenAI Images Edits</option>
                  <option value="openai_images_generations">OpenAI Images Generations</option>
                  <option value="openai_responses">OpenAI Responses（生图工具）</option>
                  <option value="ark_images_generations">Ark Images Generations</option>
                </select></label>
              </>}
              <label>Base URL<input type="url" required name="baseUrl" className={field} value={base} onChange={e => setBase(e.target.value)} /></label>
              <label>接口路径{editor.kind === "image"
                ? <input required className={field} value={endpoint} onChange={e => setEndpoint(e.target.value)} />
                : <input name="endpointPath" className={field} defaultValue={(vision ? ai?.visionEndpointPath : ai?.endpointPath) || "/chat/completions"} />}</label>
              {editor.kind !== "image" && <label>模型名<input required pattern=".*\S.*" name="model" className={field} defaultValue={vision ? ai?.visionModel || "deepseek-flash" : editor.config.model} /></label>}
              <KeyField saved={vision ? ai?.hasVisionKey : editor.config?.hasApiKey} canCopy={vision && deepSeek(base) && canCopy} />
              {editor.kind === "image" && <>
                {provider !== "volcengine_ark" && <div className="flex flex-wrap items-center gap-2">
                  <button type="button" className="ui-button ui-button--secondary" disabled={!base.trim() || loading}
                    onClick={e => discover(e.currentTarget.form!)}><ListFilter size={16} />{loading ? "读取中…" : "获取模型列表"}</button>
                  <span className="text-xs text-zinc-500">仅查询目录，不生图</span>
                </div>}
                {responses && <ModelField main label="Responses 主模型" value={main} set={setMain} models={catalog || []} />}
                <ModelField label="生图模型" value={modelId} set={setModelId} models={catalog || []} />
                {catalog && <p role="status" className="break-words text-xs leading-5 text-zinc-600">
                  {!catalog.length ? "目录为空，可手动填写。" : !selected ? "目录中未匹配到当前模型。" :
                    !declared.length ? "已找到模型，服务商未声明接口类型。" :
                    declared.includes(path) ? "服务商已列出当前接口。" : "目录未列出当前接口，已声明：" + declared.join("、") + "。"}
                  {responses && modelId && !catalog.some(m => m.id === modelId) && "目录未列出生图模型。"}
                  {responses && "尚未验证 image_generation 工具权限。"}
                </p>}
              </>}
              {editor.kind === "vision" && <label>报价识别提示词<textarea name="prompt" rows={6} className={field} defaultValue={editor.config.prompt} /></label>}
            </>}
          </fieldset>
        </div>
        <div className="ui-dialog__footer flex-wrap">
          {error && <p role="alert" className="w-full break-words text-sm text-red-700">{error}</p>}
          <button type="button" className="ui-button ui-button--secondary" onClick={onClose} disabled={saving}>取消</button>
          <button type="submit" className="ui-button ui-button--primary" disabled={saving}>{saving ? "保存中…" : "保存配置"}</button>
        </div>
      </form>
    </dialog>
  );
}
