"use client";

import { useEffect, useRef, useState } from "react";
import { AudioLines, FileAudio, Mic, Square, X } from "lucide-react";
import { api } from "@/lib/api";

const limit = 20 * 1024 * 1024;

export default function IntakeAudio({ disabled, onText, onBusy }: {
  disabled: boolean; onBusy: (value: boolean) => void; onText: (text: string) => void;
}) {
  const [phase, setPhase] = useState<"idle" | "opening" | "recording" | "uploading">("idle");
  const [clip, setClip] = useState<File | null>(null);
  const [seconds, setSeconds] = useState(0);
  const [maxSeconds, setMaxSeconds] = useState(0);
  const [error, setError] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const request = useRef<AbortController | null>(null);
  useEffect(() => { onBusy(phase !== "idle"); }, [phase, onBusy]);
  const busy = phase !== "idle" || disabled;

  useEffect(() => () => {
    request.current?.abort();
    const r = recorder.current;
    if (r) {
      r.onstop = null;
      if (r.state !== "inactive") r.stop();
      r.stream.getTracks().forEach(t => t.stop());
    }
  }, []);
  useEffect(() => {
    if (phase !== "recording") return;
    const start = Date.now();
    const timer = setInterval(() => {
      const elapsed = Math.floor((Date.now() - start) / 1000);
      setSeconds(elapsed);
      if (elapsed >= maxSeconds - 2 && recorder.current?.state === "recording") recorder.current.stop();
    }, 1000);
    return () => clearInterval(timer);
  }, [phase, maxSeconds]);

  function select(file: File) {
    if (!file.size || file.size > limit) {
      setError("录音为空或超过 20 MB，请分段录入");
      return;
    }
    setError("");
    setClip(file);
  }

  async function record() {
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
      setError("当前页面无法录音，请使用 HTTPS 打开，或改用输入法语音、上传录音");
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setPhase("opening");
    setSeconds(0);
    setError("");
    let stream: MediaStream | undefined;
    try {
      const { data } = await api.get<{ maxSeconds: number }>("/door-intake/speech-limits", { signal: controller.signal });
      if (controller.signal.aborted) return;
      setMaxSeconds(data.maxSeconds);
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (controller.signal.aborted) {
        stream.getTracks().forEach(t => t.stop());
        return;
      }
      const mimeType = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg;codecs=opus"].find(type => MediaRecorder.isTypeSupported(type));
      const r = new MediaRecorder(stream, { ...(mimeType && { mimeType }), audioBitsPerSecond: 64000 });
      recorder.current = r;
      const chunks: Blob[] = [];
      let size = 0;
      let failed = false;
      r.ondataavailable = e => {
        chunks.push(e.data);
        size += e.data.size;
        if (size > limit - 256000 && r.state === "recording") r.stop();
      };
      r.onerror = () => { failed = true; };
      r.onstop = () => {
        r.stream.getTracks().forEach(t => t.stop());
        recorder.current = null;
        setPhase("idle");
        if (failed) return setError("录音中断，请重新录制");
        const type = r.mimeType || chunks[0]?.type || "audio/webm";
        const ext = type.includes("mp4") ? "mp4" : type.includes("ogg") ? "ogg" : "webm";
        select(new File(chunks, "订单录音." + ext, { type }));
      };
      r.start(1000);
      setPhase("recording");
    } catch (err) {
      stream?.getTracks().forEach(t => t.stop());
      setPhase("idle");
      setError((err as { userMessage?: string }).userMessage || "无法使用麦克风，请检查浏览器权限或上传录音");
    }
  }

  async function transcribe() {
    if (!clip || busy) return;
    const controller = new AbortController();
    request.current = controller;
    setPhase("uploading");
    setError("");
    const body = new FormData();
    body.append("file", clip);
    body.append("consent", "true");
    try {
      const { data } = await api.post<{text:string}>("/door-intake/transcribe", body, { signal: controller.signal, timeout: 125000 });
      if (!controller.signal.aborted) {
        onText(data.text);
        setClip(null);
      }
    } catch (e) {
      setError((e as { userMessage?: string }).userMessage || "转写失败，录音仍在本页");
    } finally {
      setPhase("idle");
    }
  }

  return <div className="min-w-0 max-w-full space-y-1">
    <div className="flex flex-wrap items-center gap-1">
      {phase === "recording" ?
        <button type="button" className="ui-button ui-button--secondary !text-red-700" onClick={() => recorder.current?.stop()}>
          <Square size={15} />停止录音 {Math.floor(seconds/60)}:{String(seconds%60).padStart(2,"0")} / {maxSeconds / 60} 分钟
        </button> : clip ? <>
          <span className="max-w-full truncate">{clip.name} · {(clip.size/1048576).toFixed(2)} MB</span>
          <button type="button" title="丢弃录音" aria-label="丢弃录音" disabled={busy} onClick={() => {setClip(null);setError("");}}><X size={16}/></button>
          <button type="button" className="ui-button ui-button--secondary" disabled={busy} onClick={transcribe}>
            <AudioLines size={16}/>{phase === "uploading" ? "转写中…" : "同意上传并转写"}
          </button>
        </> : <>
          <button type="button" className="rounded-md p-2 text-zinc-700 hover:bg-zinc-100" disabled={busy}
            title="开始录音" aria-label="开始录音" onClick={record}>
            <Mic size={19}/>{phase === "opening" && "等待麦克风…"}
          </button>
          <button type="button" className="rounded-md p-2 text-zinc-700 hover:bg-zinc-100" disabled={busy}
            title="选择录音（最大 20 MB）" aria-label="选择录音" onClick={() => fileInput.current?.click()}>
            <FileAudio size={19}/>
          </button>
          <input type="file" hidden ref={fileInput} accept=".wav,.mp3,.mp4,.m4a,.webm,.ogg,.flac" onChange={e => {
            const file = e.target.files?.[0];
            if (file) select(file);
            e.target.value = "";
          }}/>
        </>}
    </div>
    {error && <p role="alert" className="text-red-700">{error}</p>}
  </div>;
}
