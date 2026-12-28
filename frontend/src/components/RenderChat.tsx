"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import RenderRecents from "./RenderRecents";
import RenderPlacement, { type Placement } from "./RenderPlacement";
import RenderStudio, {type StudioItem,type StudioEdit} from "./RenderStudio";
import { ArrowDown, ArrowUp, AtSign, BookImage, Check, Copy, Download, FolderOpen, Layers, PanelLeft, ImagePlus, MessageSquare, ScanEye,
  LoaderCircle, Pencil, Plus, Search, SlidersHorizontal, Star, X, FileBox, FileText, Trash2, RotateCcw, SquarePen, Scan } from "lucide-react";
import { downloadFileFromUrl } from "@/lib/api";
import { askRenderQuestion, listRenderConversations, getRenderConversation, type RenderConversation, deleteRenderAsset,
  type RenderAnswer, createRenderTask, getRenderTask, listRenderAssets, updateRenderAsset,
  uploadRenderAsset, type RenderAsset, type RenderModelConfig, type RenderReferenceBindings, type RenderReferenceUse,
  type RenderReferenceRole as Role, type RenderTask, type RenderTaskFile, type ReferenceRegion } from "@/lib/renderApi";
import { CHAT_CATEGORIES, chatReference as initialReference, chatReferenceUse, decorationKinds, drawingDesign,
  isDecoration, renderCategoryLabel } from "@/lib/renderAssetCategories";
import { matchAssets, searchAssets } from "@/lib/renderMentions";
import { matchOrderMaterials } from "@/lib/orderMaterials";
import { restoreRenderHistory } from "@/lib/renderHistory";
import { renderIntent, renderOptions, type RenderAction } from "@/lib/renderIntent";
import type { TaskItem } from "@/lib/types";

type Dialog = "source" | "advanced" | "model";
type Source = "direct" | "task" | "upload" | "dxf";
type Props = {
  source: { type: Source; side: "front" | "back"; dxf: File | null; busy: boolean;
    file: File | null; url?: string; set(file: File | null): void; resolve(): Promise<File | null> };
  drawing?: TaskItem;
  configs: RenderModelConfig[];
  configId: string;
  selectConfig(id: string): void;
  dialog: Dialog | null;
  open(target: Dialog, source?: Source): void;
  message: string;
  dismiss(): void;
};
const roles = { panel: "门扇", frame: "门框", trim: "门套", hardware: "五金", glass: "玻璃" };
const purposes = { panel: "门扇款式", frame: "门框", trim: "门套款式", ...decorationKinds, hardware: "五金", glass: "玻璃", texture: "纹理", color: "颜色" };
const roleKeys = Object.keys(roles) as Role[];
const thread = (t: RenderTask) => t.chat?.threadId || t.id;
const title = (t: RenderTask) => t.chat?.message || restoreRenderHistory(t).prompt || "历史效果图";
const live = (t?: RenderTask) => t?.status === "pending" || t?.status === "running";
type Turn = RenderTask | RenderAnswer;
const turnTitle = (t: Turn) => "answer" in t ? t.question : title(t);
const actionLabels = {text:"问答",vision:"看图",render:"生图"};
const actions = ["text", "vision", "render"] as const;
const errorText = (e: unknown) => (e as {userMessage?: string})?.userMessage || (e as Error)?.message || "操作失败，请重试";
type RefItem = { key: string; role: Role; use?: RenderReferenceUse; file?: File; stored?: RenderTaskFile; assetId?: string;
  region?: ReferenceRegion; placedOn?: File | string };
type AssetDraft = { name: string; category: string; aliases?: string } & ({ file: File; asset?: never } | { asset: RenderAsset; file?: never });

function materialKind(use: RenderReferenceUse) {
  if (isDecoration(use)) return use;
  if (use==="color" || use==="door-color") return "color";
  if (use==="texture" || use==="door-texture") return "texture";
  return null;
}

function canPlace(use: RenderReferenceUse) {
  return use==="auto" || use==="component" || isDecoration(use);
}

function chatAsset(asset: RenderAsset) {
  const finish = materialKind(chatReferenceUse(asset.category, asset.name));
  return {...asset, category:finish ? purposes[finish] : renderCategoryLabel(asset.category)};
}

type Preview = (src:string, title:string, task?:RenderTask, version?:number, group?:StudioItem[])=>void;
function Photo({file, url, name, preview}: {file?: File | null; url?: string; name: string; preview: Preview}) {
  const image = useRef<HTMLImageElement>(null);
  useEffect(() => {
    if (!file || !image.current || url) return;
    const src = URL.createObjectURL(file);
    image.current.src = src;
    return () => URL.revokeObjectURL(src);
  }, [file, url]);
  return url || file ? <button className="rc-photo" type="button" title={"预览" + name}
    onClick={() => {
      if (!image.current?.src) return;
      const group=image.current.closest(".rc-pictures,.rc-thumbs");
      const items=group && Array.from(group.querySelectorAll<HTMLImageElement>(".rc-photo img"),img=>({src:img.src,title:img.alt}));
      preview(image.current.src,name,undefined,undefined,items || undefined);
    }}>
    <img ref={image} alt={name} src={url || undefined}/></button> : null;
}

function refsFor(task: RenderTask): RefItem[] {
  const refs = restoreRenderHistory(task).referenceGroups.flatMap(group => [
    ...group.assetIds.map(id => ({key:id,assetId:id,role:group.role})),
    ...group.persistedFiles.map(f => ({key:f.id || f.url || "",stored:f,role:group.role})),
  ]);
  const order = task.chat?.references;
  if (order) refs.sort((a,b)=>order.indexOf(a.key)-order.indexOf(b.key));
  return refs.map(r=>({...r,use:task.chat?.referenceUses?.[r.key],region:task.chat?.referenceRegions?.[r.key]}));
}

function Duration({task}: {task: RenderTask}) {
  const [now,setNow] = useState(Date.now);
  const running = live(task);
  useEffect(()=>{
    if (!running) return;
    const timer = window.setInterval(()=>setNow(Date.now()),1000);
    return ()=>window.clearInterval(timer);
  },[running]);
  const seconds = Math.max(0, Math.floor(((running ? now : Date.parse(task.finishedAt)) -
    Date.parse(task.startedAt || task.createdAt)) / 1000));
  if (!running && !Number.isFinite(seconds)) return null;
  return <small className="rc-row rc-duration">
    {running ? <><LoaderCircle className="animate-spin"/>正在生成效果图</> : "生成用时"}
    {Number.isFinite(seconds) && " " + (seconds >= 60 ? Math.floor(seconds / 60) + " 分 " : "") + seconds % 60 + " 秒"}
  </small>;
}

function Answer({turn, fail, reuse, target, preview}: {
  turn: RenderAnswer; fail(text: string): void; reuse(): void; target?: RenderTask; preview: Preview;
}) {
  const [copied,setCopied] = useState(false);
  return <article className="rc-answer">
    <time dateTime={turn.createdAt}>{new Date(turn.createdAt).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"})}</time>
    <div className="rc-request">
      {turn.imageCount>0 && <div className="rc-thumbs">
        <small>看图 · {turn.imageCount} 张</small>
        <Photo url={target?.images[turn.imageIndex]?.src || target?.files.find(f=>f.role==="line_art")?.url} name="提问图片" preview={preview}/>
      </div>}
      <p>{turn.question}</p>
    </div>
    <p>{turn.answer}</p>
    <div className="rc-row rc-actions">
      <button title={copied?"已复制":"复制回答"} aria-label="复制回答" onClick={async()=>{
        try { await navigator.clipboard.writeText(turn.answer); setCopied(true); window.setTimeout(()=>setCopied(false),1800); }
        catch { fail("无法访问剪贴板，请手动复制回答"); }
      }}>{copied?<Check/>:<Copy/>}</button>
      <button title="用作渲染要求" aria-label="用作渲染要求" onClick={reuse}><ImagePlus/></button>
      <small>{turn.model}</small>
    </div>
  </article>;
}

function Result({task, turn, active, pick, preview, fail, locked}: {
  task: RenderTask; turn: number; active: number; pick(n: number): void;
  preview: Preview; fail(text: string): void; locked: boolean;
}) {
  const [last,setLast] = useState(0);
  const [copied,setCopied] = useState(false);
  const n = active >= 0 ? active : last;
  const image = task.images[n];
  if (!image) return null;
  const description = image.caption || "已生成 " + task.images.length + " 张效果图。";
  function select(i: number) {
    setLast(i);
    pick(i);
  }
  return <div className="rc-results">
    <div className="rc-gallery">
      <figure>
        <Photo url={image.src} name={"第"+turn+"轮版本"+(n+1)} preview={(src,label)=>preview(src,label,task,n)}/>
        <button className="rc-edit" aria-label="继续修改" disabled={locked} onClick={()=>preview(image.src,description,task,n)}><Pencil/>编辑</button>
        <button className="rc-download" title="下载效果图" aria-label="下载效果图"
          onClick={()=>void downloadFileFromUrl(image.src,"效果图-"+image.id+".png").catch(e=>fail(errorText(e)))}><Download/></button>
      </figure>
      {task.images.length>1 && <div className="rc-variants">{task.images.map((item,i)=>
        <button key={item.id} title={"版本 "+(i+1)} aria-label={"选择第 "+turn+" 轮版本 "+(i+1)}
          aria-pressed={n===i} disabled={locked} onClick={()=>select(i)}><img src={item.src} alt=""/></button>)}</div>}
    </div>
    {image.caption && <p>{image.caption}</p>}
    {task.errorMessage && <p className="rc-error">{task.errorMessage}</p>}
    <div className="rc-row rc-actions">
      <button title={copied?"已复制":"复制渲染要求"} aria-label="复制渲染要求" onClick={async()=>{
        try { await navigator.clipboard.writeText(title(task)); setCopied(true); window.setTimeout(()=>setCopied(false),1800); }
        catch { fail("无法访问剪贴板，请手动复制渲染要求"); }
      }}>{copied?<Check/>:<Copy/>}</button>
      <small>{[task.modelConfigSnapshot?.name,task.size?.toUpperCase(),"版本 "+(n+1)+"/"+task.images.length].filter(Boolean).join(" · ")}</small>
    </div>
  </div>;
}

export default function RenderChat({ source, drawing, configs, configId, selectConfig, open, dialog, message, dismiss }: Props) {
  const [tasks,setTasks] = useState<RenderTask[]>([]);
  const [studio,setStudio]=useState<{items:StudioItem[];start:number}>();
  const [history,setHistory] = useState<RenderConversation[]>([]);
  const [historyState,setHistoryState] = useState<"loading"|"ready"|"failed">("loading");
  const [retry,setRetry] = useState(0);
  const legacyOpen = dialog==="advanced";
  const [assets, setCatalog] = useState<RenderAsset[]>([]);
  const catalog = useMemo(()=>assets.map(chatAsset),[assets]);
  const [catalogBusy, setCatalogBusy] = useState(true);
  const [pane, setPane] = useState<"history" | "library" | null>(null);
  const [hideHistory, setHideHistory] = useState(()=>{
    try {return localStorage.getItem("render.history.collapsed")==="1";} catch {return false;}
  });
  const [opening,setOpening] = useState("");
  const openingRequest = useRef<AbortController | null>(null);
  const [inspectImages,setInspectImages] = useState<boolean | null>(null);
  const [hideLibrary, setHideLibrary] = useState(true);
  const [showBottom, setShowBottom] = useState(false);
  const [category, setCategory] = useState("全部");
  const [query, setQuery] = useState("");
  const [text, setText] = useState("");
  const [mode, setMode] = useState<RenderAction | "auto">("auto");
  const [answers, setAnswers] = useState<RenderAnswer[]>([]);
  const [questionThread, setQuestionThread] = useState("");
  const [asking, setAsking] = useState<"text" | "vision" | null>(null);
  const [cursor, setCursor] = useState(0);
  const [refs, setRefs] = useState<RefItem[]>([]);
  const [placement,setPlacement] = useState<Placement>();
  const [ignored, setIgnored] = useState<string[]>([]);
  const [acceptedMissing, setAcceptedMissing] = useState("");
  const [selectedId, setSelectedId] = useState("");
  const [versionIndex, setVersionIndex] = useState(0);
  const [lineOnly, setLineOnly] = useState(false);
  const index = lineOnly ? -1 : versionIndex;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [drafts,setDrafts] = useState<AssetDraft[]>([]);
  const assetEdit = drafts[0]?.asset;
  const [dragging,setDragging] = useState(false);
  const draggedRef = useRef<RefItem | null>(null);
  const [libraryError,setLibraryError] = useState("");
  const [deleting,setDeleting] = useState(false);
  const addAsset = useRef<HTMLInputElement>(null);
  const [favorite, setFavorite] = useState(true);
  const input = useRef<HTMLTextAreaElement>(null);
  const upload = useRef<HTMLInputElement>(null);
  const nextFileId = useRef(0);
  const scroll = useRef<HTMLDivElement>(null);
  const parent = tasks.find(t => t.id === selectedId);
  const pending = live(parent);
  const locked = busy || pending || source.busy || !!opening;
  const assetById = useMemo(() => new Map(catalog.map(a=>[a.id,a])),[catalog]);
  const compatible = configs.filter(c=>c.enabled && c.apiType!=="openai_images_generations" && c.capabilities?.imageToImage!==false);
  const config = compatible.find(c => c.id === configId);
  const groups = useMemo(()=>{
    const grouped = new Map<string, Turn[]>();
    for (const t of [...tasks,...answers].sort((a,b)=>Date.parse(b.createdAt)-Date.parse(a.createdAt))) {
      const key = "answer" in t ? t.threadId : thread(t);
      if (!grouped.has(key)) grouped.set(key,[]);
      grouped.get(key)!.unshift(t);
    }
    return grouped;
  },[tasks,answers]);
  const activeThread = parent ? thread(parent) : questionThread;
  const rows = useMemo(()=>{
    const all = new Map(history.map(r=>[r.id,r]));
    groups.forEach((list,id)=>{
      const latest = list[list.length-1];
      const image = list.findLast((t): t is RenderTask=>!("answer" in t));
      const row = all.get(id);
      all.set(id,{id,title:turnTitle(list[0]),...row,count:list.length,updatedAt:latest.createdAt,
        src:image?.images[0]?.src || "",status:image?.status || ""});
    });
    return Array.from(all.values()).sort((a,b)=>b.updatedAt.localeCompare(a.updatedAt));
  },[history,groups]);
  const timeline = groups.get(activeThread) || [];
  const turns = timeline.filter((t): t is RenderTask=>!("answer" in t));
  const preview:Preview=(src,label,task,version,group)=>{
    const gallery=turns.flatMap((t,i)=>t.images.map((img,j)=>({
      task:t,version:j,src:img.src,title:"第"+(i+1)+"轮版本"+(j+1),
    })));
    if (task) {
      const start=gallery.findIndex(v=>v.task.id===task.id && v.version===version);
      if (start>=0) return setStudio({items:gallery,start});
    }
    const items=(group || [{src,title:label}]).map(v=>gallery.find(g=>new URL(g.src,location.href).href===v.src) || v);
    setStudio({items,start:Math.max(0,items.findIndex(v=>new URL(v.src,location.href).href===src))});
  };
  const original = parent?.files.find(f => f.role === "line_art");
  const hasLine = !!(original || source.file || source.url);
  const params = parent ? undefined : drawing?.params;
  const mention = text.slice(0,cursor).match(/@([^@\s，。；,]*)$/);
  const matches = useMemo(() => matchAssets(catalog, text || ""), [catalog,text]);
  const orderMatches = useMemo(() => params ? matchOrderMaterials(catalog,params,source.side) : [],
    [catalog,params,source.side]);
  const ambiguous: [string, RenderAsset[]][] = [];
  const lineKey = original?.id || source.file || source.url;
  const chosen = refs.map(r=>r.placedOn && r.placedOn!==lineKey ? {...r,region:undefined} : r);
  const priorRefs = parent ? refsFor(parent) : [];
  const replaced: string[] = [];
  const toRef = (a: RenderAsset): RefItem => ({ key:a.id,assetId:a.id,...initialReference(a.category,a.name) });
  function usage(r: RefItem): RenderReferenceUse {
    if (r.use) return r.use;
    const a = assetById.get(r.key);
    const inferred = chatReferenceUse(a?.category || r.stored?.category || "", a?.name || r.stored?.originalName || "");
    if (r.role==="hardware" && isDecoration(inferred)) return "component";
    return r.role==="panel" ? inferred : materialKind(inferred) || "component";
  }
  function samePurpose(r: RefItem, asset: RenderAsset) {
    if (!r.assetId || !["颜色","纹理","拉手","门扇款式","门套款式"].includes(asset.category)) return false;
    const finish = materialKind(usage(r));
    if (finish) return purposes[finish]===asset.category;
    return (r.role==="hardware" ? assetById.get(r.assetId)?.category : purposes[r.role])===asset.category;
  }

  // User text takes precedence over order defaults and the previous turn's material.
  for (const [term, options] of matches) {
    if (options.some(a => chosen.some(r => r.key === a.id))) continue;
    const available = options.filter(a => !ignored.includes(a.id));
    if (!available.length) continue;
    if (available.length > 1) {
      if (!ambiguous.some(([name]) => name === term)) ambiguous.push([term,available]);
      continue;
    }
    const asset = available[0];
    const old = chosen.find(r => samePurpose(r,asset));
    if (old) {
      if (priorRefs.some(r => r.key === old.key) && !matchesHasId(matches,old.key)) {
        replaced.push(assetById.get(old.key)!.name);
        chosen.splice(chosen.indexOf(old),1);
      }
    }
    chosen.push(toRef(asset));
  }

  const unmatched: string[] = [];
  const orderFields: string[] = [];
  for (const slot of orderMatches) {
    const overridden = chosen.some(r=>{
      const finish = materialKind(usage(r));
      if (finish) return purposes[finish] === slot.kind;
      if (slot.use !== "component" || r.role !== slot.role || usage(r)==="locator") return false;
      if (r.role !== "hardware") return true;
      const category = assetById.get(r.key)?.category;
      return !category || category==="五金" || category===slot.kind;
    });
    if (overridden) continue;
    const label = slot.kind+"「"+slot.value+"」";
    orderFields.push(label);
    const options = slot.ids.filter(id=>!ignored.includes(id)).map(id=>assetById.get(id)!);
    if (!slot.ids.length) unmatched.push(label);
    else if (options.length>1) ambiguous.push([label,options]);
    else if (options.length===1 && !chosen.some(r=>r.key===options[0].id))
      chosen.push({...toRef(options[0]),role:slot.role,use:slot.use});
  }
  const order = params ? [drawingDesign(params,source.side),params.product_name,params.door_type,...orderFields]
    .filter(Boolean).join("，") : "";
  const missingKey = JSON.stringify([drawing?.id,source.side,unmatched]);
  const changedRefs = chosen.some((ref,i)=>{
    const old = priorRefs[i];
    return !old || old.key!==ref.key || old.role!==ref.role || usage(old)!==usage(ref) ||
      old.region?.join()!==ref.region?.join();
  });
  const auto = !text.trim() && hasLine && (order || changedRefs) ? "render" : renderIntent(text,hasLine || chosen.length>0);
  const action = mode === "auto" ? auto : mode;
  const generating = action === "render";
  const showImages = action!=="text" || (mode==="auto" && !text.trim());
  const pictureCount = Number(hasLine) + Number(!!parent?.images[index]) + chosen.length;
  const fresh = !timeline.length && !pictureCount && !source.busy && !asking;
  const compact = !!timeline.length || !!asking;
  const showContext = !parent || (inspectImages ?? changedRefs);
  const {size, count, error: optionError} = renderOptions(text);
  const sendLabel = generating ? "发送生成" : action==="vision" ? "发送看图问题" : "发送问题";
  const needsChoice = generating && !!unmatched.length && acceptedMissing!==missingKey;
  const blocked = locked || needsChoice || (action!=="text" && (catalogBusy || !!ambiguous.length || !!mention));

  useEffect(()=>()=>openingRequest.current?.abort(),[]);

  useEffect(() => {
    const controller = new AbortController();
    listRenderConversations(controller.signal).then(items=>{
      if (!controller.signal.aborted) {setHistory(items);setHistoryState("ready");}
    }).catch(()=>{if (!controller.signal.aborted) setHistoryState("failed");});
    return ()=>controller.abort();
  },[retry,legacyOpen]);

  useEffect(() => {
    if (legacyOpen) return;
    const controller = new AbortController();
    async function load() {
      setCatalogBusy(true);
      const all: RenderAsset[] = [];
      while (!controller.signal.aborted) {
        const batch = await listRenderAssets({limit:200,offset:all.length},controller.signal);
        all.push(...batch);
        if (batch.length < 200) break;
      }
      if (!controller.signal.aborted) setCatalog(all);
    }
    load().catch(e => { if (!controller.signal.aborted) setError(errorText(e)); })
      .finally(() => { if (!controller.signal.aborted) setCatalogBusy(false); });
    return () => controller.abort();
  },[legacyOpen]);

  useEffect(() => {
    if (!pending) return;
    const controller = new AbortController();
    let timer: number;
    async function poll() {
      try {
        const t = await getRenderTask(selectedId,controller.signal);
        if (controller.signal.aborted) return;
        setTasks(items=>items.map(old=>old.id===t.id?t:old));
        if (!live(t)) return;
      } catch {
        if (!controller.signal.aborted) setError("连接暂时中断，正在重试");
      }
      if (!controller.signal.aborted) timer=window.setTimeout(poll,2600);
    }
    timer=window.setTimeout(poll,1000);
    return () => {controller.abort();clearTimeout(timer);};
  },[selectedId, pending, setTasks]);

  useEffect(() => {
    const node = scroll.current;
    if (!node) return;
    node.scrollTop = node.scrollHeight;
    const observer = new ResizeObserver(()=>{ if (node.lastElementChild) node.scrollTop = node.scrollHeight; });
    if (node.lastElementChild) observer.observe(node.lastElementChild);
    // Once the user scrolls up, late image loads must not pull them back.
    const stop = () => { if (node.scrollHeight - node.scrollTop - node.clientHeight > 80) observer.disconnect(); };
    node.addEventListener("scroll",stop);
    return ()=>{observer.disconnect();node.removeEventListener("scroll",stop);};
  },[selectedId, pending, asking, activeThread, timeline.length]);

  useEffect(()=>{
    if (!input.current) return;
    input.current.style.height = "auto";
    input.current.style.height = input.current.scrollHeight + "px";
  },[text]);

  function edit(task: RenderTask, n: number) {
    if (task.id !== selectedId) {
      setSelectedId(task.id);
      setRefs([...refsFor(task), ...refs.filter(r=>r.file)]);
      setIgnored([]);
    }
    setVersionIndex(n);
    setLineOnly(false);
    setInspectImages(null);
    setError("");
    input.current?.focus();
  }

  function choose(task?: RenderTask, version=0, conversation="") {
    setQuestionThread(task ? "" : conversation);
    setMode("auto");
    setSelectedId(task?.id || "");
    setVersionIndex(Math.max(0,version));
    setLineOnly(version<0);
    setInspectImages(null);
    setRefs(task ? refsFor(task) : []);
    setAcceptedMissing("");
    setText(task?.status === "failed" ? title(task) : "");
    setIgnored([]);setError("");dismiss();setPane(null);setCursor(0);
    if (task) {
      if (compatible.some(c=>c.id === task.modelConfigId && c.hasApiKey)) selectConfig(task.modelConfigId);
    } else source.set(null);
  }
  function toggle(asset: RenderAsset) {
    if (chosen.some(r=>r.key===asset.id)) return remove(asset.id);
    setInspectImages(true);
    const same = refs.filter(r => samePurpose(r,asset) && priorRefs.some(o=>o.key===r.key));
    setRefs([...refs.filter(r=>!same.includes(r)),toRef(asset)]);
    setIgnored(ignored.filter(id=>id!==asset.id));
  }
  async function openConversation(id:string) {
    openingRequest.current?.abort();
    const request = new AbortController();
    openingRequest.current=request;
    setOpening(id);
    try {
      const data=await getRenderConversation(id,request.signal);
      if (request.signal.aborted) return;
      const images=data.tasks.sort((a,b)=>a.createdAt.localeCompare(b.createdAt));
      const last=data.answers.at(-1);
      const latest=images.at(-1);
      const target=last && latest && last.createdAt>latest.createdAt ? images.find(t=>t.id===last.taskId) : undefined;
      setTasks(old=>[...old.filter(t=>thread(t)!==id),...images]);
      setAnswers(old=>[...old.filter(t=>t.threadId!==id),...data.answers]);
      choose(target || latest,target && last ? last.imageIndex : 0,id);
    } catch(e) {
      if (!request.signal.aborted) {setError(errorText(e));setPane(null);}
    } finally {
      if (openingRequest.current===request) {openingRequest.current=null;setOpening("");}
    }
  }
  function newChat() {
    openingRequest.current?.abort();
    openingRequest.current=null;
    setOpening("");
    choose();
    requestAnimationFrame(()=>input.current?.focus());
  }
  function remove(key: string) {
    setIgnored(old=>[...old,key]);
    setRefs(old=>old.filter(r=>r.key!==key));
  }
  function removeLine() {
    source.set(null);
    setAcceptedMissing("");
    setRefs(old=>old.map(r=>r.placedOn || r.region ? {...r,region:undefined,placedOn:undefined} : r));
    setError("");
  }
  function insert(asset?: RenderAsset) {
    const start = cursor - (asset && mention ? mention[0].length : 0);
    const word = asset ? "@"+asset.name+" " : "@";
    setText(text.slice(0,start)+word+text.slice(cursor));
    const pos = start+word.length;
    setCursor(pos);
    if (asset && !chosen.some(r=>r.key===asset.id)) toggle(asset);
    requestAnimationFrame(()=>{input.current?.focus(); input.current?.setSelectionRange(pos,pos);});
  }
  function attach(files: File[], asLine=false) {
    if (locked) return;
    const images = files.filter(f=>f.type.startsWith("image/"));
    if (!images.length) return setError("请选择图片，DXF 请从结构线稿导入");
    if (asLine && !parent) source.set(images.shift()!);
    // The library filter only assigns categories to library uploads, not to chat attachments.
    const additions = images.map(file=>({key:"local-"+(++nextFileId.current),file,...initialReference("",file.name)}));
    setRefs(old=>[...old,...additions]);
    setInspectImages(true);
    setError("");
  }
  function addFiles(files: File[], ref?: RefItem, fromStar=false) {
    if (busy || !files.length || drafts.length) return;
    const invalid = files.find(file=>!file.type.startsWith("image/") || !file.size);
    if (invalid) return setLibraryError(invalid.name+" 不是有效图片，本次未添加");
    setDrafts(files.map(file=>{
      const {role,use} = ref ? {role:ref.role,use:usage(ref)} : initialReference("",file.name);
      const surface = materialKind(use);
      const suggested = use==="auto" ? "其他" : use==="locator" ? "定位图" :
        !surface && role==="hardware" && ["拉手","合页"].includes(category) ? category : purposes[surface || role];
      return {file,name:file.name.replace(/\.[^.]+$/,""),
        category:fromStar || category==="全部" || category==="收藏" ? suggested : category};
    }));
    setFavorite(fromStar || category==="收藏");
    setLibraryError("");setError("");
  }
  function closeAsset() {
    setDrafts([]);setDeleting(false);setError("");
  }
  async function saveAsset() {
    if (busy || !drafts.length || drafts.some(d=>!d.name.trim())) return;
    setBusy(true);setError("");
    try {
      if (deleting && assetEdit) {
        await deleteRenderAsset(assetEdit.id);
        remove(assetEdit.id);
        setCatalog(old=>old.filter(a=>a.id!==assetEdit.id));
        closeAsset();return;
      }
      const savedCategories = new Set<string>();
      for (const draft of drafts) {
        const tags = draft.aliases === undefined ? undefined :
          Array.from(new Set(draft.aliases.split(/[,，、;；]/).map(tag=>tag.trim()).filter(Boolean)));
        const info={category:draft.category,name:draft.name.trim(),favorite,tags};
        const a = draft.asset ? await updateRenderAsset(draft.asset.id,info) : await uploadRenderAsset({...info,file:draft.file});
        savedCategories.add(chatAsset(a).category);
        setCatalog(old=>[a,...old.filter(x=>x.id!==a.id)]);
        setRefs(old=>old.map(r=>{
          if (draft.asset) return r.assetId===draft.asset.id && draft.category!==draft.asset.category ? toRef(a) : r;
          if (r.file!==draft.file) return r;
          const ref = toRef(a);
          const finish = materialKind(usage(r));
          if (finish && purposes[finish]===draft.category) return {...r,...ref,role:r.role,use:r.use,file:undefined};
          return canPlace(usage(ref)) ? {...ref,region:r.region,placedOn:r.placedOn} : ref;
        }));
        // Only unsaved files stay in the dialog if a later upload fails.
        setDrafts(old=>old.slice(1));
      }
      setCategory(category==="收藏" && favorite ? "收藏" : savedCategories.size===1 ? [...savedCategories][0] : "全部");
      setQuery("");closeAsset();
    } catch(e) {setError(errorText(e));}
    finally {setBusy(false);}
  }
  async function askQuestion(kind: "text" | "vision") {
    if (!text.trim()) return input.current?.focus();
    if (kind==="vision" && !pictureCount) return setError("请先上传图片或选择素材");
    if (kind==="vision" && pictureCount>8) return setError("看图问答一次最多 8 张，请移除部分参考图");
    setBusy(true);setAsking(kind);setError("");dismiss();
    try {
      const pictures: (File|string)[] = [];
      if (kind==="vision") {
        if (original) pictures.push("line");
        else if (hasLine) {
          const file = await source.resolve();
          if (!file) throw new Error("请重新选择图片");
          pictures.push(file);
        }
        if (parent?.images[index]) pictures.push("result");
        for (const ref of chosen) {
          if (ref.file) pictures.push(ref.file);
          else if (ref.assetId) pictures.push("asset:"+ref.assetId);
          else if (ref.stored?.id) pictures.push("stored:"+ref.stored.id);
        }
      }
      const turn = await askRenderQuestion({question:text.trim(),mode:kind,threadId:activeThread,
        taskId:parent?.id || "",imageIndex:parent?.images[index] ? index : -1,pictures});
      setAnswers(old=>[...old,turn]);
      setInspectImages(null);
      if (!parent) setQuestionThread(turn.threadId);
      setText("");setCursor(0);setMode("auto");
      requestAnimationFrame(()=>input.current?.focus());
    } catch(e) { setError(errorText(e)); }
    finally {setAsking(null);setBusy(false);}
  }
  async function send() {
    if (blocked) return;
    if (action !== "render") return askQuestion(action);
    if (optionError) return setError(optionError);
    if (!hasLine) return open("source");
    if (!config?.hasApiKey) return setError("请选择可用的生图模型，或联系管理员在「模型配置」中启用。");
    if (!text.trim() && !order && !chosen.length) {
      setError("请填写渲染要求或选用参考素材");
      return input.current?.focus();
    }
    if (ambiguous.length || mention) return;
    try {await generate();} catch(e) {setError(errorText(e));}
  }

  async function generate(change?:StudioEdit) {
    if (!config?.hasApiKey) throw Error("请先在渲染设置中选择可用的图片模型");
    const base=change?change.item.task:parent;
    const version=change?change.item.version ?? -1:index;
    const materials=change ? base ? base.id===selectedId ? refs : refsFor(base) : [] : chosen;
    if (materials.some(r=>r.assetId && !assetById.has(r.assetId))) throw Error("请先移除失效素材");
    setBusy(true);setError("");dismiss();
    try {
      let line:File|null=null;
      if (!base) {
        if (change) {
          const response=await fetch(change.item.src);
          if (!response.ok) throw Error("无法读取原图");
          const blob=await response.blob();
          line=new File([blob],change.item.title,{type:blob.type});
        } else line=await source.resolve();
      }
      const bindings: Partial<RenderReferenceBindings> = {};
      const files: Partial<Record<Role, File[]>> = {};
      for (const role of roleKeys) {
        const list = materials.filter(r=>r.role===role);
        bindings[role] = {assetIds:list.flatMap(r=>r.assetId ? [r.assetId] : []),
          reuseIds:list.flatMap(r=>r.stored?.id ? [r.stored.id] : [])};
        files[role] = list.flatMap(r=>r.file ? [r.file] : []);
      }
      const referenceOrder = materials.map(r => r.assetId ? "asset:"+r.assetId : r.stored ? "stored:"+r.stored.id :
        "new:"+r.role+":"+files[r.role]!.indexOf(r.file!));
      const referenceRegions: Record<string,ReferenceRegion> = {};
      materials.forEach((r,i)=>{if (r.region) referenceRegions[referenceOrder[i]]=r.region;});
      const task = await createRenderTask({
        chat:{parentId:base?.id || "",imageIndex:base?.images[version] ? version : -1,referenceOrder,referenceRegions,
          referenceUses:materials.map(usage),threadId:base || change ? "" : questionThread},
        prompt:change?.text || [order ? "订单参考："+order : "",text.trim()].filter(Boolean).join("\n") || "按所选素材生成门类效果图",
        ...(change?renderOptions(change.text):{count,size}),modelConfigId:config.id,editMask:change?.mask,
        lineArt:line,
        sourceType:change ? "image" : drawing ? "task" : source.type==="dxf" ? "dxf":"image",
        sourceTaskId:change?undefined:drawing?.id,sourceSide:source.side,sourceDxf:!change && !parent && source.type==="dxf"?source.dxf:null,
        selectedAssetIds:materials.flatMap(r=>r.assetId ? [r.assetId] : []),
        referenceBindings:bindings,referenceFiles:files,tempAssets:[],
      });
      setTasks(old=>[task,...old.filter(t=>t.id!==task.id)]);
      choose(task);
      setStudio(undefined);
    }
    finally {setBusy(false);}
  }

  const showing = searchAssets(catalog,query).filter(a=>category==="全部" || (category==="收藏"?a.favorite:a.category===category));
  const saveCategories = drafts.length ? Array.from(new Set([...CHAT_CATEGORIES,"其他","定位图",...catalog.map(a=>a.category)])) : [];
  const options = mention ? searchAssets(catalog,mention[1]).slice(0,8) : [];
  const sourceName = (parent ? original?.originalName : drawing?.project || drawing?.customer || source.file?.name) || "结构线稿";
  const previous = parent?.images[index];
  // Keep the preview in the same order as the vision and generation payloads.
  const pictures = pictureCount > 0 && <div className="rc-pictures" aria-label="本轮图片" role="group" data-compact={compact}>
    {hasLine && <figure>
      <Photo file={original ? null : source.file} url={original?.url || source.url} name={sourceName} preview={preview}/>
      <span>图1</span>
      <figcaption>
        <b title={sourceName}>{sourceName}</b>
        {parent ? <small>原线稿</small> : <button disabled={locked} onClick={()=>open("source")}>更换线稿</button>}
      </figcaption>
      {!parent && <button className="rc-remove-line" aria-label="移除线稿" title="移除本轮线稿" disabled={locked} onClick={removeLine}><X/></button>}
    </figure>}
    {previous && <figure>
      <Photo url={previous.src} name="修改底图" preview={preview}/>
      <span>图{Number(hasLine)+1}</span>
      <figcaption><b>修改底图</b><small>版本 {index+1}</small></figcaption>
    </figure>}
    {chosen.map((r,position)=>{
      const a = r.assetId && assetById.get(r.assetId);
      const label = (a && a.name) || r.file?.name || r.stored?.originalName || "失效素材";
      const use = usage(r);
      const surface = materialKind(use);
      const update = (role: Role, next: RenderReferenceUse) => setRefs(chosen.map(x=>x.key===r.key ?
        {...x,role,use:next,region:(role===r.role || use==="auto") && canPlace(next) ? x.region : undefined} : x));
      return <figure key={r.key} onDragStart={e=>{
        if (!r.file || !(e.target instanceof HTMLImageElement)) return;
        draggedRef.current=r;
        e.dataTransfer.effectAllowed="copy";
      }} onDragEnd={()=>{draggedRef.current=null;}}>
        <Photo url={(a && a.url)||r.stored?.url} file={r.file} name={label} preview={preview}/>
        <span>图{position+Number(hasLine)+Number(!!previous)+1}</span>
        <figcaption className="rc-reference">
          <div className="rc-row">
            <b title={label}>{label}</b>
            {hasLine && canPlace(use) && <button title={r.region?"修改参考位置":"在线稿上框选参考位置"}
              aria-label={label+"框选位置"} disabled={locked} aria-pressed={!!r.region} onClick={e=>{
                const src=e.currentTarget.closest(".rc-pictures")?.querySelector<HTMLImageElement>(".rc-photo img")?.src;
                const thumb=e.currentTarget.closest("figure")?.querySelector("img")?.src;
                if (src && thumb) setPlacement({key:r.key,src,thumb,number:position+Number(!!previous)+2,label,region:r.region});
              }}><Scan/></button>}
            {r.file && <button disabled={busy} title="保存到素材库" aria-label="保存到素材库"
              onClick={()=>addFiles([r.file!],r,true)}><Star/></button>}
            <button disabled={busy} aria-label={"移除"+label} title="移除" onClick={()=>remove(r.key)}><X/></button>
          </div>
          <div className="rc-row rc-purpose">
            <select aria-label={label+"参考用途"} value={use==="auto" || use==="locator" ? use : surface || r.role} disabled={busy}
              onChange={e=>{
                const kind = e.target.value;
                if (kind==="texture" || kind==="color") update("panel","door-"+kind as RenderReferenceUse);
                else if (kind==="auto" || kind==="locator") update("panel",kind);
                else if (isDecoration(kind)) update(r.role==="hardware" ? "panel" : r.role,kind);
                else update(kind as Role,"component");
              }}>
              <option value="auto">自动匹配</option>
              {Object.entries(purposes).map(([key,name])=><option key={key} value={key}>{name}</option>)}
              <option value="locator">定位图</option>
            </select>
            {surface && <select aria-label={label+"作用部件"} value={use.startsWith("door-")?"door":r.role} disabled={busy}
              onChange={e=>e.target.value==="door" ? update("panel","door-"+surface as RenderReferenceUse) : update(e.target.value as Role,surface)}>
              {!isDecoration(use) && <option value="door">整门金属面</option>}
              {roleKeys.filter(k=>k!=="hardware" || !isDecoration(use)).map(k=><option key={k} value={k}>{roles[k]}</option>)}
            </select>}
          </div>
        </figcaption>
      </figure>;
    })}
  </div>;
  function panel(side:"history"|"library") {
    if (window.matchMedia("(max-width: 1240px)").matches) setPane(pane===side?null:side);
    else if (side==="history") {
      setHideHistory(!hideHistory);
      try {localStorage.setItem("render.history.collapsed",hideHistory?"0":"1");} catch {}
    }
    else setHideLibrary(!hideLibrary);
  }
  return <div className="rc" data-pane={pane} data-left={!hideHistory} data-right={!hideLibrary}
    onDragOver={e=>e.preventDefault()} onDrop={e=>{
      e.preventDefault();
      if (!studio && !drafts.length && !draggedRef.current && e.dataTransfer.files.length) attach(Array.from(e.dataTransfer.files),!hasLine);
    }}
    onPaste={e=>{if(!studio && !drafts.length && e.clipboardData.files.length){e.preventDefault();attach(Array.from(e.clipboardData.files),!hasLine);}}}>
    {placement && <RenderPlacement item={placement} close={()=>setPlacement(undefined)} save={region=>{
      setRefs(chosen.map(r=>r.key===placement.key ? {...r,region,placedOn:lineKey} : r));
      setPlacement(undefined);
    }}/>}
    {studio && <RenderStudio {...studio} locked={locked || catalogBusy} close={()=>setStudio(undefined)} submit={async change=>{
      await generate(change);
      closeAsset();
    }}/>}
    <header>
      <button title="切换对话侧栏" aria-label="历史对话" aria-controls="render-history" onClick={()=>panel("history")}><PanelLeft/></button>
      <button className="rc-new" title="新建对话" aria-label="新建对话" disabled={busy || source.busy} onClick={newChat}>
        <SquarePen/>新对话
      </button>
      <h1>{rows.find(r=>r.id===activeThread)?.name || (timeline.length ? turnTitle(timeline[0]) : "对话渲染")}</h1>
      <span className="rc-spacer"/>
      <button title="渲染设置" aria-label="渲染设置" onClick={()=>open("model")}><SlidersHorizontal/></button>
      <button title="素材库" aria-label="素材库" onClick={()=>panel("library")}><BookImage/><span>素材库</span></button>
    </header>
    {pane && <button className="rc-shade" aria-label="关闭侧栏" onClick={()=>setPane(null)}/>}
    <RenderRecents rows={rows} active={activeThread} opening={opening} locked={busy || source.busy || historyState==="loading"}
      loading={historyState==="loading"} failed={historyState==="failed"} close={()=>panel("history")}
      retry={()=>{setHistoryState("loading");setRetry(v=>v+1);}} pick={openConversation}
      change={(ids,patch)=>{
        if (patch) setHistory(rows.map(r=>ids.has(r.id)?{...r,...patch}:r));
        else {
          setHistory(old=>old.filter(r=>!ids.has(r.id)));
          setTasks(old=>old.filter(t=>!ids.has(thread(t))));
          setAnswers(old=>old.filter(t=>!ids.has(t.threadId)));
          if (ids.has(activeThread)) choose();
        }
      }}/>
    <main data-fresh={fresh}>
      <div className="rc-turns" ref={scroll} onScroll={e=>{
        const node=e.currentTarget;
        setShowBottom(node.scrollHeight-node.clientHeight-node.scrollTop>140);
      }}>
        {!compact && (!!pictureCount || source.busy) && <div className="rc-start">
          {source.busy ? <p>正在提取线稿…</p> : <>
            {pictures}
            {!hasLine && <button onClick={()=>open("source")}><ImagePlus/>添加线稿</button>}
            {order && <p>{order}</p>}
          </>}
        </div>}
        {timeline.map(t=>"answer" in t ? <Answer key={t.id} turn={t} fail={setError} preview={preview}
          target={turns.find(task=>task.id===t.taskId)} reuse={()=>{
            if (locked) return;
            const next = [text.trim(),t.answer].filter(Boolean).join("\n");
            if (next.length>3600) return setError("渲染要求超过 3600 字，请先精简内容");
            setMode("render");setText(next);setCursor(next.length);setError("");input.current?.focus();
          }}/> : <article key={t.id}>
          <time dateTime={t.createdAt}>{new Date(t.createdAt).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"})}</time>
          <div className="rc-request">
            {t.chat?.parentId && <small>基于{t.chat.imageIndex<0?"原线稿":"第 "+(turns.findIndex(o=>o.id===t.chat!.parentId)+1)+" 轮 · 版本 "+(t.chat.imageIndex+1)}</small>}
            <div className="rc-thumbs">
              <Photo url={t.files.find(f=>f.role==="line_art")?.url} name="结构线稿" preview={preview}/>
              {t.chat && t.chat.imageIndex>=0 && <Photo url={turns.find(o=>o.id===t.chat!.parentId)?.images[t.chat.imageIndex]?.src} name="修改底图" preview={preview}/>}
              {refsFor(t).map(r=>{const a=assetById.get(r.key);return <Photo key={r.key} url={a?.url || r.stored?.url} name={a?.name || r.stored?.originalName || "附件"} preview={preview}/>;})}
            </div>
            <p>{title(t)}</p>
          </div>
          <Duration task={t}/>
          {t.status==="failed" ? <p className="rc-error">{t.errorMessage || "生成失败"}</p> :
            <Result task={t} turn={turns.indexOf(t)+1} active={selectedId===t.id?versionIndex:-1} pick={n=>edit(t,n)}
              preview={preview} fail={setError} locked={locked}/>}
        </article>)}
        {asking && <article>
          <div className="rc-request"><p>{text.trim()}</p></div>
          <small className="rc-row rc-duration" role="status"><LoaderCircle className="animate-spin"/>{asking==="vision"?"正在看图…":"正在回答…"}</small>
        </article>}
      </div>
      <div className="rc-compose">
        {fresh && <h2>今天想聊什么？</h2>}
        {showBottom && !!timeline.length && <button className="rc-bottom" aria-label="回到最新消息" title="回到最新消息"
          onClick={()=>scroll.current?.scrollTo({top:scroll.current.scrollHeight,behavior:"smooth"})}><ArrowDown/></button>}
        {(error || message) && <div className="rc-row rc-error" role="status">{error || message}<button aria-label="关闭提示" onClick={()=>{setError("");dismiss();}}><X/></button></div>}
        {showImages && showContext && !pending && (parent || (action==="vision" && pictureCount>0)) && <div className="rc-row">
          {action==="vision" && <small>看图 · {pictureCount} 张</small>}
          {parent && <small>{parent.images[index] ? "已选第 "+(turns.indexOf(parent)+1)+" 轮 · 版本 "+(index+1) : "使用原线稿"}</small>}
          {parent?.images[index] && <button disabled={locked} onClick={()=>setLineOnly(true)}><RotateCcw/>{action==="vision"?"只看原稿和素材":"从线稿重做"}</button>}
          {parent && lineOnly && !!parent.images.length && <button disabled={locked} onClick={()=>setLineOnly(false)}><RotateCcw/>使用效果图</button>}
        </div>}
        {showImages && !!ambiguous.length && <div className="rc-choice" role="alert">{ambiguous[0][0]} 有同名素材，请选择
          {ambiguous[0][1].map(a=><button key={a.id} onClick={()=>toggle(a)}><img alt="" src={a.thumbnailUrl || a.url}/>{a.name}</button>)}
          <button onClick={()=>setIgnored(old=>[...old,...ambiguous[0][1].map(a=>a.id)])}>本次不用</button></div>}
        {needsChoice && !catalogBusy && !ambiguous.length && <div className="rc-choice" role="alert">
          <span>素材库未匹配：{unmatched.join("、")}</span>
          <button onClick={()=>{setHideLibrary(false);if (window.matchMedia("(max-width: 1240px)").matches) setPane("library");}}>选素材</button>
          <button onClick={()=>setAcceptedMissing(missingKey)}>缺图部分按订单文字生成</button>
        </div>}
        {showImages && !!replaced.length && <small>将替换：{replaced.join("、")}</small>}
        {compact && showImages && showContext && !pending && pictures}
        <div className="rc-input">
          {mention && <div className="rc-mentions">
            {options.map(a=><button key={a.id} onClick={()=>insert(a)}><img alt="" src={a.thumbnailUrl||a.url}/>{a.name}<small>{a.category}</small></button>)}
            {!options.length && <small>没有匹配的素材</small>}
            <button onClick={()=>setCursor(0)}>关闭</button>
          </div>}
          <textarea aria-label="渲染要求" ref={input} rows={1} maxLength={3600} disabled={busy || !!opening}
            placeholder={mode==="text"?"输入问题…":mode==="vision"?"想了解图片中的什么细节？":mode==="render"?"描述渲染要求…":parent?"提问，或描述想修改的地方…":"提问、看图或描述想生成的效果图…"}
            value={asking ? "" : text} onChange={e=>{setText(e.target.value);setCursor(e.target.selectionStart);setError("");}}
            onSelect={e=>setCursor(e.currentTarget.selectionStart)}
            onKeyDown={e=>{
              if(e.nativeEvent.isComposing)return;
              if(e.key==="Escape")setCursor(0);
              if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();if(mention){if(options.length===1)insert(options[0]);}else void send();}
            }}/>
          <div className="rc-row rc-tools">
            <input ref={upload} hidden type="file" accept="image/*" multiple aria-label="上传图片" onChange={e=>{attach(Array.from(e.target.files||[]),!hasLine);e.target.value="";}}/>
            <button title={hasLine?"临时参考图":"上传线稿及参考图"} aria-label={hasLine?"临时参考图":"上传线稿"} onClick={()=>upload.current?.click()} disabled={locked}><Plus/></button>
            <button title="引用素材" aria-label="引用素材" disabled={busy} onClick={()=>insert()}><AtSign/></button>
            <div role="group" aria-label="发送模式" className="rc-modes">
              <button aria-label="自动" aria-pressed={mode==="auto"} disabled={busy} onClick={()=>{setMode("auto");setError("");input.current?.focus();}}>
                {mode==="auto" && text.trim() ? "自动 · "+actionLabels[action] : "自动"}
              </button>
              {actions.map(kind=><button key={kind} aria-label={actionLabels[kind]} title={actionLabels[kind]}
                aria-pressed={mode===kind} disabled={busy} onClick={()=>{setMode(kind);setError("");input.current?.focus();}}>
                {kind==="text"?<MessageSquare/>:kind==="vision"?<ScanEye/>:<ImagePlus/>}{actionLabels[kind]}
              </button>)}
            </div>
            <span className="rc-spacer"/>
            {parent && showImages && !pending && pictureCount>0 && <button
              aria-label={showContext?"收起本轮图片":"展开本轮图片"} aria-expanded={showContext}
              title={(showContext?"收起":"查看")+"本轮图片 · "+pictureCount+" 张"+(previous?"":" · 使用原线稿")}
              onClick={()=>setInspectImages(!showContext)}><Layers/></button>}
            <button className="rc-send" aria-label={sendLabel}
              title={generating ? optionError || [sendLabel,config?.name,size.toUpperCase(),count+" 张"].filter(Boolean).join(" · ") : sendLabel}
              onClick={()=>void send()} disabled={blocked || (!generating && !text.trim())}>
              {busy||pending?<LoaderCircle className="animate-spin"/>:<ArrowUp/>}</button>
          </div>
        </div>
        {fresh && <div className="rc-sources">
          <button onClick={()=>upload.current?.click()}><ImagePlus/>上传线稿</button>
          <button onClick={()=>open("source","task")}><FolderOpen/>关联图纸</button>
          <button onClick={()=>open("source","dxf")}><FileBox/>DXF</button>
          <button onClick={()=>open("source","upload")}><FileText/>订货单</button>
        </div>}
      </div>
    </main>
    <aside className="rc-library" data-dragging={dragging}
      onDragOver={e=>{
        e.preventDefault();e.stopPropagation();
        const accepted = !busy && (!!draggedRef.current?.file || e.dataTransfer.types.includes("Files"));
        e.dataTransfer.dropEffect=accepted ? "copy" : "none";
        setDragging(accepted);
      }}
      onDragLeave={e=>{
        if (!(e.relatedTarget instanceof Node) || !e.currentTarget.contains(e.relatedTarget)) setDragging(false);
      }}
      onDrop={e=>{
        e.preventDefault();e.stopPropagation();setDragging(false);
        const ref = draggedRef.current;
        draggedRef.current=null;
        if (ref?.file) addFiles([ref.file],ref);
        else addFiles(Array.from(e.dataTransfer.files));
      }}>
      <div className="rc-row"><h2>素材库</h2>
        <button aria-label="收起素材库" title="收起素材库" onClick={()=>panel("library")}><X/></button></div>
      <label className="rc-search"><Search/><input placeholder="搜索名称、编号或标签" value={query} onChange={e=>setQuery(e.target.value)}/></label>
      <div className="rc-cats">{Array.from(new Set(["全部","收藏",...CHAT_CATEGORIES,...catalog.map(a=>a.category)])).map(c=>
        <button aria-pressed={category===c} key={c} onClick={()=>setCategory(c)}>{c}</button>)}</div>
      <input hidden type="file" aria-label="上传素材文件" ref={addAsset} accept="image/*" multiple onChange={e=>{
        addFiles(Array.from(e.target.files || []));e.target.value="";
      }}/>
      {libraryError && <div className="rc-row rc-error" role="alert">{libraryError}
        <button aria-label="关闭素材提示" onClick={()=>setLibraryError("")}><X/></button></div>}
      <div className="rc-grid" key={category}>
        <button className="rc-add" title="点击或拖入图片添加素材" aria-label="添加素材" disabled={busy} onClick={()=>addAsset.current?.click()}>
          <Plus/>{dragging?"松开添加":"添加素材"}</button>
        {showing.map(a=><div key={a.id}>
          <button className="rc-pick" aria-pressed={chosen.some(r=>r.key===a.id)} onClick={()=>toggle(a)}>
            <img src={a.thumbnailUrl||a.url} loading="lazy" alt=""/><b title={a.name}>{a.name}</b>
          </button>
          <button className="rc-star" title={a.favorite?"取消收藏":"收藏"} aria-label={(a.favorite?"取消收藏":"收藏")+a.name}
            onClick={()=>void updateRenderAsset(a.id,{favorite:!a.favorite}).then(updated=>setCatalog(prev=>prev.map(x=>x.id===updated.id?updated:x))).catch(e=>setError(errorText(e)))}>
            <Star fill={a.favorite?"#f6b83e":"none"}/></button>
          <button className="rc-star rc-asset-edit" title="编辑素材" aria-label={"编辑素材："+a.name} disabled={busy} onClick={()=>{
            setDrafts([{asset:a,name:a.name,category:a.category}]);setFavorite(a.favorite);setLibraryError("");setError("");
          }}><Pencil/></button>
        </div>)}
      </div>
      {!showing.length && <small>{catalogBusy?"加载中…":"暂无匹配素材"}</small>}
    </aside>
    {drafts.length>0 && <div className="rc-overlay"><div className="rc-save" role="dialog" aria-label={assetEdit?"编辑素材":"保存到素材库"}>
      <h2>{deleting?"从素材库删除？":assetEdit?"编辑素材":"保存到素材库"}</h2>
      <div className="rc-drafts" data-batch={drafts.length>1}>
        {drafts.map((draft,i)=>{
          const update = (patch: Partial<Pick<AssetDraft,"name"|"category"|"aliases">>) =>
            setDrafts(old=>old.map(d=>d===draft ? {...d,...patch} : d));
          const suffix = drafts.length>1 ? " "+(i+1) : "";
          return <div className="rc-draft" key={i}>
            <Photo file={draft.file} name={draft.name} url={draft.asset?.url} preview={preview}/>
            {!deleting && <>
              <input aria-label={"素材名称"+suffix} value={draft.name} disabled={busy} onChange={e=>update({name:e.target.value})}/>
              <select aria-label={"素材分类"+suffix} value={draft.category} disabled={busy} onChange={e=>update({category:e.target.value})}>
                {saveCategories.map(c=><option key={c}>{c}</option>)}
              </select>
              {drafts.length===1 && <label className="grid gap-1">订单别名与标签
                <input value={draft.aliases ?? draft.asset?.tags?.join("，") ?? ""} disabled={busy}
                  placeholder="多个名称用逗号分隔" onChange={e=>update({aliases:e.target.value})}/>
              </label>}
              {drafts.length>1 && <button title="移除此图" aria-label={"移除待上传图片"+suffix} disabled={busy}
                onClick={()=>setDrafts(old=>old.filter(d=>d!==draft))}><X/></button>}
            </>}
          </div>;
        })}
      </div>
      {deleting ? <p>删除「{assetEdit?.name}」会影响其他人选用该素材。</p> : <>
      <label><input type="checkbox" checked={favorite} disabled={busy} onChange={e=>setFavorite(e.target.checked)}/> 同时收藏</label>
      </>}
      {error && <p className="rc-error">{error}</p>}
      <div className="rc-row">{assetEdit && !deleting && <button className="rc-danger" title="删除素材" aria-label="删除素材" disabled={busy} onClick={()=>setDeleting(true)}><Trash2/></button>}
      <span className="rc-spacer"/><button disabled={busy} onClick={closeAsset}>取消</button>
      <button className={deleting?"rc-danger":"rc-send"} disabled={busy || catalogBusy || drafts.some(d=>!d.name.trim())}
        onClick={()=>void saveAsset()}>{busy ? <LoaderCircle className="animate-spin"/> : deleting?"确认删除":drafts.length>1?"保存 "+drafts.length+" 张":"保存"}</button></div>
    </div></div>}
  </div>;
}

function matchesHasId(matches: Map<string, RenderAsset[]>,id: string) {
  return Array.from(matches.values()).some(items=>items.some(item=>item.id===id));
}
