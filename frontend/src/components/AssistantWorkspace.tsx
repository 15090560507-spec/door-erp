"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { isAxiosError } from "axios";
import { ArrowUp, ArrowUpRight, Bot, Calculator, Check, ChevronRight, Download, FileText, ImagePlus,
  Images, LayoutGrid, LoaderCircle, Maximize2, MessageSquarePlus, PanelRight, Paperclip, PencilRuler,
  RefreshCw, Search, Sparkles, X } from "lucide-react";
import { useAuth, useModule } from "@/hooks/useAuth";
import { api, apiErrorMessage, downloadFileFromUrl, getTasks } from "@/lib/api";
import { requestAppNavigation } from "@/lib/navigationGuard";
import type { TaskItem } from "@/lib/types";
import "./assistant.css";

const spaces = {
  任务总览: { href: "/dashboard", icon: LayoutGrid },
  图纸绘制: { href: "/dashboard", icon: PencilRuler },
  报价系统: { href: "/quote", icon: Calculator },
  效果渲染: { href: "/render", icon: Images },
};
type Space = keyof typeof spaces;
type Destination = { page: Space; id: string };
type Order = {
  id: string; customer: string; door: string; width?: number; height?: number;
  project: string; color: string; handle: string; actions: string[]; question: string;
  fromWeixin?: boolean; quoteStage?: string;
};
type Turn = { mid: string; question: string; answer: string };
type Session = { stamp: string; order: Order | null; turns: Turn[]; deliveries: string[] };
type Result = Session & { image?: string; destination?: Destination };
type Attachment = Pick<Result, "image" | "destination">;
const actionLabels: Record<string, string> = {
  "同步到ERP": "创建绘图任务", "确认报价": "确认保存报价", "确认生成效果图": "确认付费出图",
  "取消修改": "取消修改", "预览修改稿": "预览修改稿",
};
const pages: Record<string, string> = {
  "/assistant": "AI 企业助手", "/render": "效果渲染", "/quote": "报价系统",
};

function TaskPicker({ choose, disabled }: { choose: (id: string) => void; disabled: boolean }) {
  const [query, setQuery] = useState("");
  const [rows, setRows] = useState<TaskItem[]>([]);
  const [note, setNote] = useState("正在读取任务…");
  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const data = await getTasks({ compact: true, limit: 8, q: query.trim() || undefined }, controller.signal);
        if (controller.signal.aborted) return;
        setRows(data.tasks);
        setNote(data.tasks.length ? "" : "未找到匹配的绘图任务");
      } catch (err) {
        if (!controller.signal.aborted) setNote(apiErrorMessage(err, "无法读取任务"));
      }
    }, query ? 280 : 0);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [query]);
  return <>
    <label className="ea-search"><Search size={16} /><input aria-label="查找绘图任务" placeholder="搜索客户、项目或订单"
      value={query} onChange={e => { setQuery(e.target.value); setRows([]); setNote("查找中…"); }} /></label>
    {note && <p className="ea-note">{note}</p>}
    {rows.map(t => <button type="button" key={t.id} className="ea-task" disabled={disabled} onClick={() => choose(t.id)}>
      <span><strong>{t.customer}</strong> <small>#{t.id}</small>
        <small>{[t.door_type, t.size, t.status].filter(Boolean).join(" · ")}</small></span><ChevronRight size={16} />
    </button>)}
  </>;
}

function readImage(file: File) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(new Error("图片读取失败"));
    reader.readAsDataURL(file);
  });
}

function PrivateImage({ src, alt }: { src: string; alt: string }) {
  // These in-memory data URLs have no public source or known aspect ratio.
  // eslint-disable-next-line @next/next/no-img-element
  return <img src={src} alt={alt} />;
}

function MessageBody({ turn, media, navigate, preview, fail }: {
  turn: Turn; media?: Attachment; navigate: (destination: Destination) => void;
  preview: (url: string) => void; fail: (error: string) => void;
}) {
  const parts = turn.answer.split(/(CAD:[a-f0-9]{32})/g);
  return <article className="ea-turn">
    {turn.question && <div className="ea-ask">{turn.question}</div>}
    <div className="ea-answer">
      <Bot size={21} />
      <div>
        {parts.map((part, i) => i % 2
          ? <button key={i} className="ea-link" onClick={() => void downloadFileFromUrl("/api/assistant/cad/" + part.slice(4) + "/dxf", "door.dxf")
              .catch(() => fail("无法下载，方案可能已过期或原单已变化。"))}><Download size={15} />下载 DXF</button>
          : part)}
        {media?.destination && <div><button className="ea-link" onClick={() => navigate(media.destination!)}>
          打开{media.destination.page}{media.destination.id && " #" + media.destination.id}<ArrowUpRight size={15} /></button></div>}
        {media?.image && <div>
          <button className="ea-result" onClick={() => preview(media.image!)} aria-label="放大图片">
            <PrivateImage alt="助手返回的业务图片" src={media.image} /></button>
          <a className="ea-link" href={media.image} download={"ERP-" + turn.mid + ".jpg"}><Download size={15} />下载原图</a>
        </div>}
      </div>
    </div>
  </article>;
}

export default function AssistantWorkspace({ pageTask }: { pageTask: string }) {
  const path = usePathname();
  const router = useRouter();
  const moduleName = useModule();
  const { setModule } = useAuth();
  const full = path === "/assistant";
  const page = path === "/dashboard" ? moduleName : pages[path];
  const [open, setOpen] = useState(false);
  const [showDetails, setShowDetails] = useState(false);
  const [chooseOrder, setChooseOrder] = useState(false);
  const [session, setSession] = useState<Session | null>(null);
  const [media, setMedia] = useState<Record<string, Attachment>>({});
  const [text, setText] = useState("");
  const [images, setImages] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [pending, setPending] = useState("");
  const [preview, setPreview] = useState("");
  const [reading, setReading] = useState(false);
  const [loading, setLoading] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const orderPanel = useRef<HTMLElement>(null);
  const file = useRef<HTMLInputElement>(null);
  const history = useRef<HTMLDivElement>(null);
  const lock = useRef(false);
  const picture = useRef<HTMLDialogElement>(null);
  const visible = !!page && (full || open);
  const order = session?.order;
  const subject = order ? [order.customer, order.id ? "#" + order.id : "草稿"].filter(Boolean).join(" · ") : "";
  const busy = !!pending || loading || reading;
  const blocked = !session || busy;
  const ticket = session?.deliveries[0];

  const receive = useCallback((result: Result) => {
    const { image, destination, ...snapshot } = result;
    const last = snapshot.turns.at(-1);
    setMedia(previous => {
      const retained: Record<string, Attachment> = {};
      for (const { mid } of snapshot.turns) if (previous[mid]) retained[mid] = previous[mid];
      if (last && (image || destination)) retained[last.mid] = { image, destination };
      return retained;
    });
    setSession(snapshot);
  }, []);

  const refresh = useCallback(async () => {
    if (lock.current) return;
    lock.current = true;
    setLoading(true);
    setError("");
    try { receive((await api.get<Session>("/assistant/state")).data); }
    catch (err) { setError(apiErrorMessage(err, "暂时无法读取对话")); }
    finally { lock.current = false; setLoading(false); }
  }, [receive]);

  useEffect(() => {
    if (!visible) return;
    const timer = setTimeout(() => void refresh(), 0);
    return () => clearTimeout(timer);
  }, [visible, refresh]);

  useEffect(() => {
    if (!visible || busy || error || text || images.length || chooseOrder) return;
    const sync = () => void refresh();
    window.addEventListener("focus", sync);
    return () => window.removeEventListener("focus", sync);
  }, [visible, busy, error, text, images.length, chooseOrder, refresh]);

  useEffect(() => {
    if (!visible) return;
    function escape(e: KeyboardEvent) {
      if (e.key !== "Escape" || picture.current?.open) return;
      if (showDetails) setShowDetails(false);
      else if (!full) setOpen(false);
    }
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [visible, full, showDetails]);

  useEffect(() => {
    if (!ticket || !visible) return;
    const interval = setInterval(async () => {
      if (lock.current) return;
      lock.current = true;
      try {
        const { data } = await api.post<Result | {status: "pending" | "stale"}>("/assistant/delivery/" + ticket);
        if (!("status" in data)) receive(data);
        else if (data.status === "stale") {
          setSession(s => s && { ...s, deliveries: s.deliveries.filter(t => t !== ticket) });
          setError("渲染任务已失效或订单已切换，请核对当前订单。");
        }
      } catch (err) {
        clearInterval(interval);
        setError(apiErrorMessage(err, "取图失败，请刷新对话"));
        setSession(s => s && { ...s, deliveries: s.deliveries.filter(t => t !== ticket) });
      } finally { lock.current = false; }
    }, 4500);
    return () => clearInterval(interval);
  }, [ticket, visible, receive]);

  useEffect(() => {
    const panel = history.current;
    if (panel) panel.scrollTop = panel.scrollHeight;
  }, [session, pending, visible, showDetails]);

  async function submit(command?: string) {
    const message = command ?? text.trim();
    const uploads = command ? [] : images;
    if (!session || busy || (!message && !uploads.length)) return;
    if (lock.current) { setError("正在核对渲染结果，请稍后再发送。"); return; }
    lock.current = true;
    setError(""); setPending(message || "图片"); setShowDetails(false);
    const mid = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, "0")).join("");
    try {
      const { data } = await api.post<Result>("/assistant/message", {
        page, mid, text: message, images: uploads, stamp: session.stamp,
      }, { timeout: 150000, headers: { Accept: "application/json, image/jpeg" } });
      receive(data);
      if (!command) { setText(""); setImages([]); }
      setChooseOrder(false);
    } catch (err) {
      if (isAxiosError(err) && err.response?.status === 409) {
        try {
          receive((await api.get<Session>("/assistant/state")).data);
          setError("进度有变化，已刷新。请核对当前订单后再发送。");
        } catch {
          setError("进度有变化，请刷新核对当前订单。");
        }
      } else setError(apiErrorMessage(err, "未收到结果，请刷新核对后再操作。"));
    } finally { setPending(""); lock.current = false; }
  }

  async function newChat() {
    if (!session || busy || lock.current || !window.confirm("结束当前网页对话？将清除助手草稿、待确认操作和对话记录。ERP 原单、已保存报价和微信对话不受影响。")) return;
    lock.current = true;
    setLoading(true);
    try {
      receive((await api.post<Session>("/assistant/reset", { stamp: session.stamp })).data);
      setText(""); setImages([]); setMedia({}); setChooseOrder(false); setError(""); setShowDetails(false);
    } catch (err) { setError(apiErrorMessage(err)); }
    finally { setLoading(false); lock.current = false; }
  }

  async function attach(files: File[]) {
    if (!files.length || busy) return;
    if (files.length + images.length > 3 || files.some(f => !["image/png", "image/jpeg", "image/webp"].includes(f.type) || f.size > 8 * 1024 ** 2)) {
      setError("最多添加 3 张 JPG、PNG 或 WebP 图片，每张不超过 8 MB。"); return;
    }
    setReading(true); setError("");
    try {
      const next = images.concat(await Promise.all(files.map(readImage)));
      if (next.reduce((total, url) => total + url.length, 0) > 14000000) setError("图片总大小超过 10 MB，请压缩后再发。");
      else setImages(next);
    } catch { setError("无法读取图片。"); }
    finally { setReading(false); }
  }

  async function navigate(destination?: Destination) {
    if (destination?.page === page && (!destination.id || destination.id === pageTask || page === "任务总览")) {
      setShowDetails(false);
      setChooseOrder(false);
      return;
    }
    if (!(await requestAppNavigation())) return;
    if (!destination) { router.push("/assistant"); return; }
    const { page: name, id } = destination;
    if (!Object.hasOwn(spaces, name)) return;
    const url = spaces[name].href;
    const query = id && name !== "任务总览" ? "?taskId=" + encodeURIComponent(id) : "";
    if (name === "任务总览" || name === "图纸绘制") setModule(name);
    setShowDetails(false);
    setOpen(true);
    if (path === url && query && id !== pageTask) window.location.assign(url + query);
    else if (path !== url) router.push(url + query);
  }

  if (!page) return null;
  if (!visible) return <button className="ea-launch" type="button" aria-label="打开 AI 企业助手" title="打开 AI 企业助手"
    onClick={() => { setOpen(true); setShowDetails(false); }}><Bot size={21} /><span>助手</span></button>;
  const details = showDetails || (full && !order) || chooseOrder;
  const select = (id: string) => { setChooseOrder(false); void submit("ERP #" + id); };
  return <aside className={"ea " + (full ? "ea-full" : "ea-drawer")} aria-label="AI 企业助手">
    <header className="ea-head">
      <Bot size={22} /><h1>AI 企业助手</h1>
      <div className="ea-tools">
        <button title="刷新对话" aria-label="刷新对话" disabled={busy} onClick={refresh}><RefreshCw size={16} /></button>
        <button title="新对话" aria-label="新对话" disabled={blocked} onClick={newChat}><MessageSquarePlus size={18} /></button>
        <button className="ea-toggle" aria-pressed={showDetails} title="订单工作区" aria-label="订单工作区"
          onClick={() => { setShowDetails(!showDetails); setChooseOrder(false); }}><PanelRight size={17} /></button>
        {!full && <><button title="进入助手" aria-label="进入助手" onClick={() => void navigate()}><Maximize2 size={16} /></button>
          <button title="关闭助手" aria-label="关闭助手" onClick={() => setOpen(false)}><X size={19} /></button></>}
      </div>
    </header>
    <div className={"ea-layout" + (showDetails || chooseOrder ? " ea-view-order" : "")}>
      <div className="ea-conversation">
        {!full && pageTask && pageTask !== order?.id && <div className="ea-target">
          {order && <p>当前对话：{subject}</p>}
          <button className="ea-bring" disabled={blocked} onClick={() => select(pageTask)}>
            <FileText size={15} />{order ? "切换到" : "带入"}本页已保存订单 #{pageTask}<ChevronRight size={15} />
          </button>
        </div>}
        <div className="ea-history" ref={history} aria-live="polite">
          <div className="ea-limit">
            {!session?.turns.length && !pending && <div className="ea-welcome">
              <Sparkles size={29} /><h2>{loading ? "正在读取对话…" : order ? order.customer || "当前订单" : "今天处理哪一单？"}</h2>
              {!order && <div className="ea-examples">
                {["今日绘图任务总览", "哪些订单还没报价？", "核对最近一单的参数"].map(example =>
                  <button key={example} disabled={blocked} onClick={() => { setText(example); input.current?.focus(); }}>{example}</button>)}
              </div>}
            </div>}
            {session?.turns.map(t => <MessageBody key={t.mid} turn={t} media={media[t.mid]} fail={setError}
              navigate={navigate} preview={url => { setPreview(url); picture.current?.showModal(); }} />)}
            {pending && <div className="ea-ask">{pending}</div>}
            {(pending || ticket) && <div className="ea-note"><LoaderCircle className="animate-spin" size={16} />{pending ? "正在处理…" : "正在生成效果图…"}</div>}
          </div>
        </div>
        <div className="ea-composer ea-limit">
          {order?.fromWeixin && <div className="ea-note" role="status"><RefreshCw size={14} />
            <span>{["微信接续", subject, order.quoteStage].filter(Boolean).join(" · ")}</span>
          </div>}
          {error && <div role="alert" className="ea-error">{error}<button aria-label="关闭提示" onClick={() => setError("")}><X size={15} /></button></div>}
          {!!order?.actions.length && <div className="ea-actions">{order.actions.map(command =>
            <button className="ea-link" key={command} disabled={blocked} onClick={() => {
              if (["预览修改稿", "取消修改"].includes(command) || window.confirm([subject, actionLabels[command] + "？",
                command === "确认生成效果图" ? "将调用图像模型，可能产生费用。" : "请先核对上方的明细。"].join(" · "))) void submit(command);
            }}><Check size={15} />{actionLabels[command]}</button>)}</div>}
          <div className="ea-input" onDragOver={e => e.preventDefault()} onDrop={e => { e.preventDefault(); void attach(Array.from(e.dataTransfer.files)); }}>
            {images.length > 0 && <div className="ea-files">{images.map((url, i) => <div key={i}><PrivateImage src={url} alt={"附图 " + (i+1)} />
              <button aria-label="移除附图" disabled={busy} onClick={() => setImages(images.filter((_, j) => i !== j))}><X size={14} /></button></div>)}</div>}
            <textarea rows={2} ref={input} aria-label="发送需求" maxLength={24000} placeholder="说说你要处理的事…" value={text} disabled={!!pending}
              onChange={e => setText(e.target.value)}
              onPaste={e => { if (e.clipboardData.files.length) { e.preventDefault(); void attach(Array.from(e.clipboardData.files)); } }}
              onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void submit(); } }} />
            <div className="ea-controls">
              <input type="file" accept="image/jpeg,image/png,image/webp" hidden multiple ref={file}
                onChange={e => { void attach(Array.from(e.target.files || [])); e.target.value = ""; }} />
              <button title="添加图片" aria-label="添加图片" disabled={busy || images.length === 3} onClick={() => file.current?.click()}><ImagePlus size={19} /></button>
              <button className="ea-context" onClick={() => {
                setShowDetails(true); setChooseOrder(!order);
                requestAnimationFrame(() => {
                  const panel = orderPanel.current;
                  if (!panel) return;
                  panel.scrollTop = 0;
                  panel.querySelector<HTMLElement>(order ? "button" : "input")?.focus();
                });
              }}>
                <Paperclip size={14} /><span>{subject || "选择订单"}</span></button>
              <button className="ea-send" title="发送" aria-label="发送" disabled={blocked || (!text.trim() && !images.length)} onClick={() => void submit()}><ArrowUp size={20} /></button>
            </div>
          </div>
        </div>
      </div>
      {(full || details) && <section className="ea-info" ref={orderPanel}>
        <div className="ea-info-title"><h2>{order && !chooseOrder ? "当前订单" : "绘图任务"}</h2>
          {order && <button className="ea-link" onClick={() => setChooseOrder(!chooseOrder)}>{chooseOrder ? "返回订单" : "切换订单"}</button>}
          <button className="ea-toggle" aria-label="返回对话" onClick={() => { setShowDetails(false); setChooseOrder(false); }}><X size={18} /></button>
        </div>
        {(!order || chooseOrder) ? <TaskPicker choose={select} disabled={blocked} /> : <>
          <h3>{order.customer || "新订单"}</h3><small>{order.id ? "ERP #" + order.id : "网页草稿"}</small>
          <dl>{[["项目", order.project], ["门型", order.door], ["尺寸", order.width && order.height ? order.width + " × " + order.height + " mm" : ""],
            ["颜色", order.color], ["拉手尺寸", order.handle], ["报价", order.quoteStage]].map(([key,value]) => value ? <div key={key}><dt>{key}</dt><dd>{value}</dd></div> : null)}</dl>
          {order.question && <p className="ea-question">{order.question}</p>}
          {order.id && (Object.keys(spaces) as Space[]).map(name => {
            const Icon = spaces[name].icon;
            return <button key={name} className="ea-jump" onClick={() => void navigate({page:name,id:order.id})}>
              <Icon size={17} />{name}<ArrowUpRight size={15} /></button>;
          })}
        </>}
      </section>}
    </div>
    <dialog ref={picture} className="ea-lightbox" onClose={() => setPreview("")} onClick={e => { if (e.target === e.currentTarget) picture.current?.close(); }}>
      <button aria-label="关闭大图" onClick={() => picture.current?.close()}><X size={20} /></button>
      {preview && <PrivateImage src={preview} alt="业务图片大图" />}
    </dialog>
  </aside>;
}
