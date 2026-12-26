"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowUp, ImagePlus, LoaderCircle, PencilLine, X } from "lucide-react";
import { api } from "@/lib/api";
import IntakeAudio from "./IntakeAudio";
import { encodeImage, LinkPhoto, type ReferenceEditor } from "./DoorReferences";
import type { IntakeResult } from "./DoorIntake";

type Turn = { text: string; images: File[]; reply: string; question: string };
type Props = {
  text: string;
  editor: ReferenceEditor;
  initialTranscript: string;
  images: File[];
  setImages: (images: File[]) => void;
  onTextChange: (text: string) => void;
  question: string;
  known: Record<string, unknown>;
  onResult: (result: IntakeResult, turn: number) => void;
  onReset: () => void;
  busy: boolean;
  setBusy: (busy: boolean) => void;
};

function Thumbnail({ file, label }: { file: File; label: string }) {
  const preview = useRef<HTMLImageElement>(null);
  const full = useRef<HTMLImageElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const src = URL.createObjectURL(file);
    if (preview.current) preview.current.src = src;
    if (full.current) full.current.src = src;
    return () => URL.revokeObjectURL(src);
  }, [file]);
  return <>
    <button type="button" title="查看原图" className="block" onClick={() => dialog.current?.showModal()}>
      {/* eslint-disable-next-line @next/next/no-img-element -- local file preview, never fetched by Next */}
      <img ref={preview} alt={label} className="h-16 w-16 rounded border border-zinc-200 bg-white object-contain"/>
    </button>
    <dialog ref={dialog} aria-label={label} className="m-auto max-w-[94vw] rounded-lg backdrop:bg-black/60" onClick={() => dialog.current?.close()}>
      {/* eslint-disable-next-line @next/next/no-img-element -- same local blob as the preview */}
      <img ref={full} alt={label} className="max-h-[85vh] max-w-full object-contain"/>
      <button type="button" aria-label="关闭预览" className="absolute right-2 top-2 rounded-full bg-white p-2 text-black"><X size={18}/></button>
    </dialog>
  </>;
}

export default function DoorChat({ editor, images, setImages, initialTranscript, text, onTextChange, question, known, onResult, onReset, busy, setBusy }: Props) {
  const [turns, setTurns] = useState<Turn[]>(initialTranscript
    ? [{ text: initialTranscript, images: [], reply: "已载入微信原文，尚未填入表单。", question: "" }] : []);
  const [greeting] = useState(text ? "可以直接发送原文，也可以补充图片和录音。" : "这单是哪位客户的？先告诉我门型和尺寸吧，也可以发张图。");
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  const log = useRef<HTMLDivElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [turns, sending, question]);

  // The form and its autosave keep a plain transcript, without assistant replies or attachments.
  const sent = turns.map(turn => turn.text).filter(Boolean).join("\n");
  const draft = sent ? text.slice(sent.length).replace(/^\n/, "") : text;
  const canSend = !busy && (!!draft.trim() || images.length > 0) && draft.length <= 24000;
  function edit(value: string) {
    onTextChange([sent, value].filter(Boolean).join("\n"));
    setError("");
  }
  function attach(files: FileList) {
    if (busy) return;
    const next = [...images, ...Array.from(files)];
    if (next.length > 3) return setError("每条消息最多 3 张图片");
    if (next.some(f => !["image/jpeg", "image/png", "image/webp"].includes(f.type) || !f.size || f.size > 8 * 1024 * 1024)) {
      return setError("请选择 8 MB 以内的 JPG、PNG 或 WebP 图片");
    }
    setImages(next);
    setError("");
  }

  async function send() {
    if (!canSend) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setSending(true);
    setError("");
    try {
      const history = turns.slice(-5).map(t => ({ text: t.text.slice(-500), reply: t.reply, question: t.question }));
      const context = JSON.stringify({ history, known, question: turns.length ? question : greeting });
      const urls = await Promise.all(images.map(encodeImage));
      const { data } = await api.post<IntakeResult>("/door-intake/extract",
        { text: draft, context: context.length <= 12000 ? context : JSON.stringify({ history: history.slice(-1), question }), images: urls },
        { timeout: 115000, signal: controller.signal });
      if (controller.signal.aborted) return;
      const reply = data.reply || (data.fields.length ? "这次识别到 " + data.fields.length + " 项。" : "这次没有识别到明确的新参数。");
      const previous = turns.map((t, i) => i === turns.length - 1 ? { ...t, question } : t);
      setTurns([...previous, { text: draft, images, reply, question: "" }]);
      setImages([]);
      onResult(data, turns.length + 1);
    } catch (err) {
      const message = (err as { userMessage?: string }).userMessage || "发送失败，请重试";
      setError(message + (images.length ? " 请确认「图片理解」模型支持图片输入。" : ""));
    } finally {
      if (!controller.signal.aborted) {
        setBusy(false);
        setSending(false);
      }
    }
  }

  return <>
    <div role="log" ref={log} aria-label="开单对话" className="max-h-72 space-y-3 overflow-y-auto overscroll-contain break-words pr-1 leading-6">
      {!turns.length && <p className="text-zinc-700">{greeting}</p>}
      {turns.map((turn, i) => <div key={i} className="space-y-2">
        <div className="ml-auto w-fit max-w-[90%] whitespace-pre-wrap rounded-lg bg-blue-50 px-3 py-2 text-blue-950 lg:mr-72 lg:max-w-[calc(100%-18rem)]">
          {!!turn.images.length && <div className="flex flex-wrap gap-2">
            {turn.images.map((file, j) => <div key={j}>
              <Thumbnail file={file} label={"第 " + (i+1) + " 轮图 " + (j+1)}/>
              <LinkPhoto file={file} editor={editor}/>
            </div>)}
          </div>}
          {turn.text}
        </div>
        <div className="w-fit max-w-[95%] rounded-lg bg-zinc-100 px-3 py-2">
          <p>{turn.reply}</p>
          <p className="font-medium">{i === turns.length - 1 ? question : turn.question}</p>
        </div>
      </div>)}
      {sending && <p role="status" className="text-blue-700">正在核对订单信息…</p>}
    </div>
    <div className="rounded-lg border border-zinc-300 bg-white p-2 focus-within:border-blue-500 focus-within:ring-2 focus-within:ring-blue-100"
      onPaste={e => {if (e.clipboardData.files.length) { e.preventDefault(); attach(e.clipboardData.files); }}}
      onDragOver={e => e.preventDefault()} onDrop={e => { e.preventDefault(); attach(e.dataTransfer.files); }}>
      {!!images.length && <div className="flex flex-wrap gap-3 p-1">
        {images.map((file, i) => <div key={i} className="relative">
          <Thumbnail file={file} label={"待发送图片 " + (i+1)}/>
          <LinkPhoto file={file} editor={editor}/>
          <button type="button" disabled={busy} aria-label={"移除图片 " + (i+1)} title="移除图片"
            className="absolute -right-2 -top-2 rounded-full bg-zinc-800 p-1 text-white"
            onClick={() => {setImages(images.filter((_, j) => i !== j));setError("");}}><X size={13}/></button>
        </div>)}
      </div>}
      <textarea value={draft} disabled={busy} aria-label="开单原文" rows={2}
        className="block w-full resize-y !border-0 !bg-transparent p-2 !shadow-none !outline-none"
        placeholder={turns.length ? "补充信息或修改上一条参数…" : "输入开单要求，或粘贴聊天记录、截图…"}
        onKeyDown={e => {
          if (e.key === "Enter" && !e.nativeEvent.isComposing && !e.shiftKey && window.matchMedia("(pointer: fine)").matches) {
            e.preventDefault();
            void send();
          }
        }}
        onChange={e => edit(e.target.value)}/>
      <div className="mt-1 flex flex-wrap items-center gap-1">
        <input type="file" hidden ref={picker} aria-label="开单图片" multiple accept="image/jpeg,image/png,image/webp"
          onChange={e => { if (e.target.files) attach(e.target.files); e.target.value = ""; }}/>
        <button type="button" title="上传图片（最多 3 张，每张 8 MB）" aria-label="上传图片" disabled={busy}
          className="rounded-md p-2 text-zinc-700 hover:bg-zinc-100" onClick={() => picker.current?.click()}><ImagePlus size={19}/></button>
        <IntakeAudio onBusy={setBusy} disabled={sending} onText={t => edit([draft.trim(), t].filter(Boolean).join("\n"))}/>
        {!!turns.length && <button type="button" className="rounded-md p-2 text-zinc-600 hover:bg-zinc-100"
          aria-label="编辑全部原文" title="编辑全部原文，重置对话及待确认项" disabled={busy}
          onClick={() => {
            if (window.confirm("保留文字原文和已填表单，清除对话图片及待确认项？")) {
              setTurns([]); setImages([]); setError(""); onReset();
            }
          }}><PencilLine size={17}/></button>}
        <button type="button" title="发送" aria-label="发送" disabled={!canSend} onClick={send}
          className="ml-auto rounded-full bg-blue-600 p-2 text-white hover:bg-blue-700 disabled:bg-zinc-200 disabled:text-zinc-500">
          {sending ? <LoaderCircle size={19} className="animate-spin"/> : <ArrowUp size={19}/>}
        </button>
      </div>
    </div>
    <p className="text-xs text-zinc-500">文字由对话模型处理，上传图片由图片理解模型识别 · 原文随表单保存，仅手动关联的图片随单保存</p>
    {draft.length > 24000 && <p role="alert" className="text-red-700">单条消息超过 24000 字，请分段发送</p>}
    {error && <p role="alert" className="text-red-700">{error}</p>}
  </>;
}
