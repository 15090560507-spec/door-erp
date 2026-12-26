"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { X } from "lucide-react";
import { updateAiConfig } from "@/lib/quoteApi";
import type { AiConfig } from "@/lib/quoteTypes";
import { createRenderModelConfig, updateRenderModelConfig, type RenderModelConfig } from "@/lib/renderApi";

export type ModelEditor =
  | { kind: "chat" | "vision" | "speech"; config: AiConfig }
  | { kind: "image"; config?: RenderModelConfig };

interface Props {
  editor: ModelEditor;
  onClose: () => void;
  onAiSaved: (config: AiConfig) => void;
  onImageSaved: (config: RenderModelConfig) => void;
}

const field = "mt-1 block w-full rounded-md border border-zinc-300 px-3 py-2 text-sm font-normal text-zinc-900 focus:border-blue-600 focus:outline-blue-600";

const asrUrl = "https://api.deepseek.com/v1/tools/asr";
const deepSeek = (url?: string) => ["https://api.deepseek.com", "https://api.deepseek.com/v1"].includes(url?.replace(/\/+$/, "") || "");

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

export default function AiConfigModal({ editor, onClose, onAiSaved, onImageSaved }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const image = editor.kind === "image" ? editor.config : undefined;
  const [apiType, setApiType] = useState(image?.apiType || "openai_images_edits");
  const [endpoint, setEndpoint] = useState(image?.endpoint || "/images/edits");
  const ai = editor.kind === "image" ? undefined : editor.config;
  const vision = editor.kind === "vision";
  const [base, setBase] = useState(vision ? ai?.visionBaseUrl || "https://api.deepseek.com" : editor.config?.baseUrl || "");
  const [asr, setAsr] = useState(!ai?.speechUrl || ai.speechUrl === asrUrl);
  const canCopy = ai?.hasApiKey && deepSeek(ai.baseUrl);
  const title = editor.kind === "chat" ? "对话" : vision ? "图片理解" : editor.kind === "speech" ? "语音输入"
    : image ? "编辑生图模型" : "新增生图模型";

  useEffect(() => {
    const node = dialog.current!;
    node.showModal();
    return () => node.close();
  }, []);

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
          endpoint: endpoint.trim(), apiType,
        };
        const saved = image ? await updateRenderModelConfig(image.id, input)
          : await createRenderModelConfig({ ...input, defaultSize: "original", timeoutSeconds: 180, enabled: true });
        onImageSaved(saved);
      } else {
        const copy = data.has("copyKey");
        const patch = editor.kind === "speech"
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
      <form className="ui-dialog" onSubmit={save}>
        <div className="ui-dialog__header">
          <h2 id="model-editor-title" className="ui-dialog__title">{title}</h2>
          <button type="button" className="ui-dialog__close" aria-label="关闭" disabled={saving} onClick={onClose}><X size={18} /></button>
        </div>
        <div className="ui-dialog__body">
          <fieldset disabled={saving} className="grid min-w-0 gap-4 text-[13px] font-medium text-zinc-700">
            {editor.kind === "speech" ? <>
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
                <label>服务商<select name="provider" className={field} defaultValue={image?.provider || "image2_proxy"}>
                  <option value="image2_proxy">Image2 中转站</option>
                  <option value="openai_compatible">OpenAI 兼容</option>
                  <option value="volcengine_ark">火山方舟</option>
                </select></label>
                <label>接口类型<select className={field} value={apiType} onChange={event => {
                  const type = event.target.value;
                  setApiType(type);
                  if (["/images/edits", "/images/generations"].includes(endpoint))
                    setEndpoint(type === "openai_images_edits" ? "/images/edits" : "/images/generations");
                }}>
                  <option value="openai_images_edits">OpenAI Images Edits</option>
                  <option value="openai_images_generations">OpenAI Images Generations</option>
                  <option value="ark_images_generations">Ark Images Generations</option>
                </select></label>
              </>}
              <label>Base URL<input type="url" required name="baseUrl" className={field} value={base} onChange={e => setBase(e.target.value)} /></label>
              <label>接口路径{editor.kind === "image"
                ? <input required className={field} value={endpoint} onChange={e => setEndpoint(e.target.value)} />
                : <input name="endpointPath" className={field} defaultValue={(vision ? ai?.visionEndpointPath : ai?.endpointPath) || "/chat/completions"} />}</label>
              <label>模型名<input required pattern=".*\S.*" name="model" className={field} defaultValue={vision ? ai?.visionModel || "deepseek-flash" : editor.config?.model ?? "image2"} /></label>
              <KeyField saved={vision ? ai?.hasVisionKey : editor.config?.hasApiKey} canCopy={vision && deepSeek(base) && canCopy} />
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
