"use client";

import { useEffect, useState, type ReactNode } from "react";
import { ImageIcon, ScanLine, Plug, MessageSquareText, Mic, Pencil, Plus, RefreshCw } from "lucide-react";
import AiConfigModal, { type ModelEditor } from "@/components/AiConfigModal";
import { getAiConfig, testModelConnection } from "@/lib/quoteApi";
import type { AiConfig } from "@/lib/quoteTypes";
import { listRenderModelConfigs, updateRenderModelConfig, type RenderModelConfig } from "@/lib/renderApi";

function ModelRow({ kind, imageId, name, address, ready, disabled, edit, children }: {
  kind: ModelEditor["kind"]; imageId?: string; name?: string; address?: string; ready: boolean; disabled?: boolean;
  edit: () => void; children?: ReactNode;
}) {
  const [testing, setTesting] = useState(false);
  const [status, setStatus] = useState("");
  async function test() {
    if (testing || (kind !== "image" && !window.confirm("将发送一条测试请求，可能产生少量费用。继续吗？"))) return;
    setTesting(true);
    setStatus("");
    try {
      setStatus(await testModelConnection(kind, imageId));
    } catch (err) {
      setStatus((err as { userMessage?: string }).userMessage || "连接测试失败");
    } finally {
      setTesting(false);
    }
  }
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-zinc-200 py-4">
      <div className="min-w-0 grow basis-52 break-all">
        <div className="text-sm font-semibold text-zinc-900">{name || "未配置"}</div>
        {address && <p className="mt-1 text-xs text-zinc-500">{address}</p>}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <span className={"flex items-center gap-1.5 whitespace-nowrap text-xs " +
          (disabled ? "text-zinc-500" : ready ? "text-emerald-700" : "text-amber-700")}>
          <span className="h-1.5 w-1.5 rounded-full bg-current" />
          {disabled ? "已停用" : ready ? "已配置" : "待配置"}
        </span>
        {children}
        <button type="button" disabled={!ready || testing || disabled} onClick={test}
          className="ui-button ui-button--secondary"><Plug size={14} />{testing ? "检查中…" : kind === "image" ? "查模型" : "测试"}</button>
        <button type="button" onClick={edit} className="ui-button ui-button--secondary"><Pencil size={14} />编辑</button>
      </div>
      {status && <p role="status" className="w-full text-sm text-zinc-700">{status}</p>}
    </div>
  );
}

export default function ModelsPage() {
  const [ai, setAi] = useState<AiConfig>();
  const [images, setImages] = useState<RenderModelConfig[]>([]);
  const [editor, setEditor] = useState<ModelEditor>();
  const [version, setVersion] = useState(0);
  const [loading, setLoading] = useState(true);
  const [changing, setChanging] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    Promise.all([getAiConfig(), listRenderModelConfigs(true)]).then(([config, items]) => {
      if (!active) return;
      setAi(config);
      setImages(items);
    }).catch(() => {
      if (active) setError("读取模型配置失败，请重试。");
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [version]);

  function replaceImage(item: RenderModelConfig) {
    setImages(current => current.some(c => c.id === item.id)
      ? current.map(c => c.id === item.id ? item : c)
      : [...current, item]);
  }

  async function toggle(image: RenderModelConfig) {
    setChanging(true);
    setError("");
    try {
      replaceImage(await updateRenderModelConfig(image.id, { enabled: !image.enabled }));
    } catch {
      setError("更新生图模型状态失败，请重试。");
    } finally {
      setChanging(false);
    }
  }

  // Match the ERP WeChat renderer: most recently updated image-editing connection.
  const weixin = images.filter(c => c.enabled && c.hasApiKey && c.apiType !== "openai_images_generations" && c.capabilities?.imageToImage !== false)
    .sort((a, b) => (b.updatedAt || b.createdAt || "").localeCompare(a.updatedAt || a.createdAt || ""))[0];

  return (
    <div className="workspace-page">
      <div className="mx-auto max-w-5xl">
        <header className="flex items-center justify-between gap-3 border-b border-zinc-300 pb-4">
          <h1 className="text-[22px] font-bold">模型配置</h1>
          <button title="重新读取配置" aria-label="重新读取配置" className="ui-button ui-button--secondary ui-button--icon"
            disabled={loading || changing} onClick={() => { setError(""); setLoading(true); setVersion(v => v + 1); }}>
            <RefreshCw size={16} className={loading ? "animate-spin" : ""} />
          </button>
        </header>
        {loading && <p role="status" className="py-4 text-sm text-zinc-600">正在读取配置…</p>}
        {error && <p role="alert" className="py-4 text-sm text-red-700">{error}</p>}
        {!loading && ai && <fieldset disabled={changing} className="min-w-0 border-0 p-0">
          <section className="pt-7">
            <h2 className="flex items-center gap-2 font-semibold"><MessageSquareText size={18} className="text-blue-700" />对话</h2>
            <p className="mt-1.5 text-[13px] text-zinc-600">渲染问答、网页开单、微信接单、转写文字整理</p>
            <ModelRow kind="chat" key={ai.updatedAt} name={ai.model} address={ai.baseUrl} ready={Boolean(ai.hasApiKey && ai.model && ai.baseUrl)}
              edit={() => setEditor({ kind: "chat", config: ai })} />
          </section>
          <section className="pt-7">
            <h2 className="flex items-center gap-2 font-semibold"><ScanLine size={18} className="text-blue-700" />图片理解</h2>
            <p className="mt-1.5 text-[13px] text-zinc-600">渲染看图问答、开单读图、报价识别、图案识别</p>
            <ModelRow kind="vision" key={ai.updatedAt} name={ai.visionModel} address={ai.visionBaseUrl}
              ready={Boolean(ai.hasVisionKey && ai.visionModel && ai.visionBaseUrl)}
              edit={() => setEditor({ kind: "vision", config: ai })} />
          </section>
          <section className="pt-7">
            <h2 className="flex items-center gap-2 font-semibold"><Mic size={18} className="text-blue-700" />语音输入</h2>
            <p className="mt-1.5 text-[13px] text-zinc-600">网页授权录音转写 · 微信不上传录音</p>
            <ModelRow kind="speech" key={ai.updatedAt} name={ai.speechModel} address={ai.speechUrl} ready={Boolean(ai.hasSpeechKey && ai.speechModel && ai.speechUrl)}
              edit={() => setEditor({ kind: "speech", config: ai })} />
          </section>
          <section className="pt-7">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="flex items-center gap-2 font-semibold"><ImageIcon size={18} className="text-blue-700" />图片生成</h2>
              <button className="ui-button ui-button--primary" onClick={() => setEditor({ kind: "image" })}><Plus size={16} />新增生图模型</button>
            </div>
            <p className="mt-1.5 break-all text-[13px] text-zinc-600">效果渲染 · 微信效果图：{weixin?.name || "无可用图生图模型"}</p>
            {!images.length && <p className="border-b border-zinc-200 py-4 text-sm text-zinc-500">暂无生图模型</p>}
            {images.map(image => (
              <ModelRow kind="image" imageId={image.id} key={image.id + (image.updatedAt || "")} name={image.name}
                address={[image.apiType === "openai_responses" && "Responses", image.responseModel, image.model, image.baseUrl].filter(Boolean).join(" · ")}
                ready={Boolean(image.hasApiKey && image.baseUrl && image.model)} disabled={!image.enabled}
                edit={() => setEditor({ kind: "image", config: image })}>
                <button type="button" role="switch" aria-label={image.name} aria-checked={image.enabled}
                  title={image.enabled ? "停用模型" : "启用模型"} onClick={() => toggle(image)}
                  className={"relative h-6 w-10 shrink-0 rounded-full transition-colors " + (image.enabled ? "bg-blue-600" : "bg-zinc-400")}>
                  <span className={"absolute top-1 h-4 w-4 rounded-full bg-white shadow-sm " + (image.enabled ? "right-1" : "left-1")} />
                </button>
              </ModelRow>
            ))}
          </section>
        </fieldset>}
      </div>
      {editor && <AiConfigModal editor={editor} onClose={() => setEditor(undefined)} onAiSaved={setAi} onImageSaved={replaceImage} />}
    </div>
  );
}
