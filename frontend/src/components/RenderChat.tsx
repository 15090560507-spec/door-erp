"use client";

import { useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { ArrowDown, ArrowUp, AtSign, BookImage, Check, Copy, Download, FolderOpen, History, ImagePlus, MessageSquare, ScanEye,
  LoaderCircle, Pencil, Plus, Search, SlidersHorizontal, Star, X, FileBox, FileText, PanelsTopLeft, RotateCcw, SquarePen } from "lucide-react";
import { downloadFileFromUrl } from "@/lib/api";
import { askRenderQuestion, listRenderAnswers, type RenderAnswer, createRenderTask, getRenderTask, listRenderAssets, RENDER_CATEGORIES, updateRenderAsset,
  uploadRenderAsset, type RenderAsset, type RenderModelConfig, type RenderReferenceBindings,
  type RenderReferenceRole as Role, type RenderTask, type RenderTaskFile } from "@/lib/renderApi";
import { renderCategoryRole } from "@/lib/renderAssetCategories";
import { matchAssets, searchAssets } from "@/lib/renderMentions";
import { restoreRenderHistory } from "@/lib/renderHistory";
import { renderIntent, renderOptions, type RenderAction } from "@/lib/renderIntent";
import type { TaskItem } from "@/lib/types";

type Dialog = "source" | "advanced";
type Source = "direct" | "task" | "upload" | "dxf";
type Props = {
  source: { type: Source; side: "front" | "back"; dxf: File | null; busy: boolean;
    file: File | null; url?: string; set(file: File | null): void; resolve(): Promise<File | null> };
  drawing?: TaskItem;
  configs: RenderModelConfig[];
  configId: string;
  selectConfig(id: string): void;
  tasks: RenderTask[];
  setTasks: Dispatch<SetStateAction<RenderTask[]>>;
  preview(src: string, title: string): void;
  dialog: Dialog | null;
  open(target: Dialog, source?: Source): void;
  message: string;
  dismiss(): void;
};
const roles = { panel: "门扇", frame: "门框", trim: "门套", hardware: "五金", glass: "玻璃" };
const roleKeys = Object.keys(roles) as Role[];
const thread = (t: RenderTask) => t.chat?.threadId || t.id;
const title = (t: RenderTask) => t.chat?.message || restoreRenderHistory(t).prompt || "历史效果图";
const live = (t?: RenderTask) => t?.status === "pending" || t?.status === "running";
type Turn = RenderTask | RenderAnswer;
const turnTitle = (t: Turn) => "answer" in t ? t.question : title(t);
const actionLabels = {text:"问答",vision:"看图",render:"生图"};
const actions = ["text", "vision", "render"] as const;
const errorText = (e: unknown) => (e as {userMessage?: string})?.userMessage || (e as Error)?.message || "操作失败，请重试";
type RefItem = { key: string; role: Role; file?: File; stored?: RenderTaskFile; assetId?: string };

function Photo({file, url, name, preview}: {file?: File | null; url?: string; name: string; preview: Props["preview"]}) {
  const image = useRef<HTMLImageElement>(null);
  useEffect(() => {
    if (!file || !image.current || url) return;
    const src = URL.createObjectURL(file);
    image.current.src = src;
    return () => URL.revokeObjectURL(src);
  }, [file, url]);
  return url || file ? <button className="rc-photo" type="button" title={"预览" + name}
    onClick={() => { if (image.current?.src) preview(image.current.src,name); }}>
    <img ref={image} alt={name} src={url || undefined}/></button> : null;
}

function refsFor(task: RenderTask): RefItem[] {
  const refs = restoreRenderHistory(task).referenceGroups.flatMap(group => [
    ...group.assetIds.map(id => ({key:id,assetId:id,role:group.role})),
    ...group.persistedFiles.map(f => ({key:f.id || f.url || "",stored:f,role:group.role})),
  ]);
  const order = task.chat?.references;
  return order ? refs.sort((a,b)=>order.indexOf(a.key)-order.indexOf(b.key)) : refs;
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
  turn: RenderAnswer; fail(text: string): void; reuse(): void; target?: RenderTask; preview: Props["preview"];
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
  preview: Props["preview"]; fail(text: string): void; locked: boolean;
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
        <Photo url={image.src} name={"第"+turn+"轮版本"+(n+1)} preview={preview}/>
        <button className="rc-edit" aria-label="继续修改" disabled={locked} onClick={()=>select(n)}><Pencil/>编辑</button>
        <button className="rc-download" title="下载效果图" aria-label="下载效果图"
          onClick={()=>void downloadFileFromUrl(image.src,"效果图-"+image.id+".png").catch(e=>fail(errorText(e)))}><Download/></button>
      </figure>
      {task.images.length>1 && <div className="rc-variants">{task.images.map((item,i)=>
        <button key={item.id} title={"版本 "+(i+1)} aria-label={"选择第 "+turn+" 轮版本 "+(i+1)}
          aria-pressed={n===i} disabled={locked} onClick={()=>select(i)}><img src={item.src} alt=""/></button>)}</div>}
    </div>
    <p>{description}</p>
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

export default function RenderChat({ source, drawing, tasks, setTasks, configs, configId, selectConfig, open, dialog, preview, message, dismiss }: Props) {
  const [catalog, setCatalog] = useState<RenderAsset[]>([]);
  const [catalogBusy, setCatalogBusy] = useState(true);
  const [pane, setPane] = useState<"history" | "library" | null>(null);
  const [hideHistory, setHideHistory] = useState(true);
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
  const [ignored, setIgnored] = useState<string[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [index, setIndex] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saveFile, setSaveFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [saveCategory, setSaveCategory] = useState("门扇款式");
  const [favorite, setFavorite] = useState(true);
  const input = useRef<HTMLTextAreaElement>(null);
  const upload = useRef<HTMLInputElement>(null);
  const nextFileId = useRef(0);
  const scroll = useRef<HTMLDivElement>(null);
  const parent = tasks.find(t => t.id === selectedId);
  const pending = live(parent);
  const locked = busy || pending || source.busy;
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
  const timeline = groups.get(activeThread) || [];
  const turns = timeline.filter((t): t is RenderTask=>!("answer" in t));
  const original = parent?.files.find(f => f.role === "line_art");
  const hasLine = !!(original || source.file || source.url);
  const params = !parent && drawing?.params;
  const order = params ? [params.product_name, params.door_type, params.ys, source.side === "front" ? params.zmks : params.fmks,
    source.side === "front" ? params.zmls : params.fmls, params.has_outer && params.trim_style_outer, params.has_inner && params.trim_style_inner]
    .filter(Boolean).join("，") : "";
  const mention = text.slice(0,cursor).match(/@([^@\s，。；,]*)$/);
  const matches = useMemo(() => matchAssets(catalog, text || ""), [catalog,text]);
  const orderMatches = useMemo(() => matchAssets(catalog,order),[catalog,order]);
  const ambiguous: [string, RenderAsset[]][] = [];
  const chosen = refs.slice();
  const replaced: string[] = [];
  const toRef = (a: RenderAsset): RefItem => ({ key:a.id,assetId:a.id,role:renderCategoryRole(a.category) });

  // User text takes precedence over order defaults and the previous turn's material.
  for (const [term, options] of [...matches, ...orderMatches]) {
    if (options.some(a => chosen.some(r => r.key === a.id))) continue;
    const available = options.filter(a => !ignored.includes(a.id));
    if (!available.length) continue;
    if (available.length > 1) {
      if (!ambiguous.some(([name]) => name === term)) ambiguous.push([term,available]);
      continue;
    }
    const asset = available[0];
    const old = chosen.find(r => r.assetId && assetById.get(r.assetId)?.category === asset.category);
    if (old && ["颜色","拉手","门扇款式","门套款式"].includes(asset.category)) {
      if (!matches.has(term)) continue;
      if (parent && refsFor(parent).some(r => r.key === old.key) && !matchesHasId(matches,old.key)) {
        replaced.push(assetById.get(old.key)!.name);
        chosen.splice(chosen.indexOf(old),1);
      }
    }
    chosen.push(toRef(asset));
  }

  const auto = !text.trim() && !parent && hasLine && (order || chosen.length) ? "render" : renderIntent(text,hasLine || chosen.length>0);
  const action = mode === "auto" ? auto : mode;
  const generating = action === "render";
  const showImages = action!=="text" || (mode==="auto" && !text.trim());
  const pictureCount = Number(hasLine) + Number(!!parent?.images[index]) + chosen.length;
  const fresh = !timeline.length && !pictureCount && !source.busy && !asking;
  const compact = !!timeline.length || !!asking;
  const {size, count, error: optionError} = renderOptions(text);
  const sendLabel = generating ? "发送生成" : action==="vision" ? "发送看图问题" : "发送问题";
  const blocked = locked || (action!=="text" && (catalogBusy || !!ambiguous.length || !!mention));

  useEffect(() => {
    const controller = new AbortController();
    listRenderAnswers(controller.signal).then(items=>{
      if (!controller.signal.aborted) setAnswers(old=>[...items,...old.filter(a=>!items.some(t=>t.id===a.id))]);
    }).catch(()=>{ if (!controller.signal.aborted) setError("问答记录加载失败，请刷新重试"); });
    return ()=>controller.abort();
  },[]);

  useEffect(() => {
    if (dialog) return;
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
  },[dialog]);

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
    setIndex(n);
    setError("");
    input.current?.focus();
  }

  function choose(task?: RenderTask, version=0, conversation="") {
    setQuestionThread(task ? "" : conversation);
    setMode("auto");
    setSelectedId(task?.id || "");
    setIndex(version);
    setRefs(task ? refsFor(task) : []);
    setText(task?.status === "failed" ? title(task) : "");
    setIgnored([]);setError("");dismiss();setPane(null);setCursor(0);
    if (task) {
      if (compatible.some(c=>c.id === task.modelConfigId && c.hasApiKey)) selectConfig(task.modelConfigId);
    } else source.set(null);
  }
  function toggle(asset: RenderAsset) {
    if (chosen.some(r=>r.key===asset.id)) return remove(asset.id);
    const same = refs.filter(r => r.assetId && assetById.get(r.assetId)?.category === asset.category &&
      ["颜色","拉手","门扇款式","门套款式"].includes(asset.category) && parent && refsFor(parent).some(o=>o.key===r.key));
    setRefs([...refs.filter(r=>!same.includes(r)),toRef(asset)]);
    setIgnored(ignored.filter(id=>id!==asset.id));
  }
  function remove(key: string) {
    setIgnored(old=>[...old,key]);
    setRefs(old=>old.filter(r=>r.key!==key));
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
    const role = category==="全部"||category==="收藏"?"panel":renderCategoryRole(category);
    const additions = images.map(file=>({key:"local-"+(++nextFileId.current),file,role}));
    setRefs(old=>[...old,...additions]);
    setError("");
  }
  async function saveAsset() {
    if (!saveFile || !name.trim()) return;
    setBusy(true);
    try {
      const a = await uploadRenderAsset({file:saveFile,category:saveCategory,name:name.trim(),favorite});
      setCatalog(old=>[a,...old]);setRefs(old=>old.map(r=>r.file===saveFile ? toRef(a) : r));
      setCategory(saveCategory);setQuery("");setSaveFile(null);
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
    if (chosen.some(r=>r.assetId && !assetById.has(r.assetId))) return setError("请先移除失效素材");
    setBusy(true);setError("");dismiss();
    try {
      const bindings: Partial<RenderReferenceBindings> = {};
      const files: Partial<Record<Role, File[]>> = {};
      for (const role of roleKeys) {
        const list = chosen.filter(r=>r.role===role);
        bindings[role] = {assetIds:list.flatMap(r=>r.assetId ? [r.assetId] : []),
          reuseIds:list.flatMap(r=>r.stored?.id ? [r.stored.id] : [])};
        files[role] = list.flatMap(r=>r.file ? [r.file] : []);
      }
      const referenceOrder = chosen.map(r => r.assetId ? "asset:"+r.assetId : r.stored ? "stored:"+r.stored.id :
        "new:"+r.role+":"+files[r.role]!.indexOf(r.file!));
      const task = await createRenderTask({
        chat:{parentId:parent?.id || "",imageIndex:parent?.images[index] ? index : -1,referenceOrder,threadId:parent ? "" : questionThread},
        prompt:[order ? "订单参考："+order : "",text.trim()].filter(Boolean).join("\n") || "按所选素材生成门类效果图",
        count,size,modelConfigId:config.id,
        lineArt:parent ? null : await source.resolve(),
        sourceType:drawing ? "task" : source.type==="dxf" ? "dxf":"image",
        sourceTaskId:drawing?.id,sourceSide:source.side,sourceDxf:!parent && source.type==="dxf"?source.dxf:null,
        selectedAssetIds:chosen.flatMap(r=>r.assetId ? [r.assetId] : []),
        referenceBindings:bindings,referenceFiles:files,tempAssets:[],
      });
      setTasks(old=>[task,...old.filter(t=>t.id!==task.id)]);
      choose(task);
    } catch(e) { setError(errorText(e)); }
    finally {setBusy(false);}
  }

  const showing = searchAssets(catalog,query).filter(a=>category==="全部" || (category==="收藏"?a.favorite:a.category===category));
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
    </figure>}
    {previous && <figure>
      <Photo url={previous.src} name="修改底图" preview={preview}/>
      <span>图{Number(hasLine)+1}</span>
      <figcaption><b>修改底图</b><small>版本 {index+1}</small></figcaption>
    </figure>}
    {chosen.map((r,position)=>{
      const a = r.assetId && assetById.get(r.assetId);
      const label = (a && a.name) || r.file?.name || r.stored?.originalName || "失效素材";
      return <figure key={r.key}>
        <Photo url={(a && a.url)||r.stored?.url} file={r.file} name={label} preview={preview}/>
        <span>图{position+Number(hasLine)+Number(!!previous)+1}</span>
        <figcaption>
          <b title={label}>{label}</b>
          <div className="rc-row">
            <select aria-label={label+"作用部件"} value={r.role} disabled={busy}
              onChange={e=>setRefs(chosen.map(x=>x.key===r.key?{...r,role:e.target.value as Role}:x))}>
              {roleKeys.map(k=><option key={k} value={k}>{roles[k]}</option>)}
            </select>
            {r.file && <button disabled={busy} title="保存到素材库" aria-label="保存到素材库" onClick={()=>{setSaveFile(r.file!);setName(label.replace(/\.[^.]+$/,""));setSaveCategory(RENDER_CATEGORIES.includes(category)?category:"门扇款式");}}><Star/></button>}
            <button disabled={busy} aria-label={"移除"+label} title="移除" onClick={()=>remove(r.key)}><X/></button>
          </div>
        </figcaption>
      </figure>;
    })}
  </div>;
  function panel(side:"history"|"library") {
    if (window.matchMedia("(max-width: 1240px)").matches) setPane(pane===side?null:side);
    else if (side==="history") setHideHistory(!hideHistory);
    else setHideLibrary(!hideLibrary);
  }
  return <div className="rc" data-pane={pane} data-left={!hideHistory} data-right={!hideLibrary}
    onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault();attach(Array.from(e.dataTransfer.files),!hasLine);}}
    onPaste={e=>{if(e.clipboardData.files.length){e.preventDefault();attach(Array.from(e.clipboardData.files),!hasLine);}}}>
    <header>
      <button title="历史对话" aria-label="历史对话" onClick={()=>panel("history")}><History/></button>
      <h1>{timeline.length ? turnTitle(timeline[0]) : "对话渲染"}</h1>
      <button title="新建对话" aria-label="新建对话" disabled={busy || source.busy} onClick={()=>choose()}><SquarePen/></button>
      <span className="rc-spacer"/>
      <button title="专业工具与历史记录" aria-label="专业工具与历史记录" onClick={()=>open("advanced")}><SlidersHorizontal/></button>
      <button title="素材库" aria-label="素材库" onClick={()=>panel("library")}><BookImage/><span>素材库</span></button>
    </header>
    {pane && <button className="rc-shade" aria-label="关闭侧栏" onClick={()=>setPane(null)}/>}
    <aside className="rc-history">
      <div className="rc-row"><h2>最近对话</h2><button aria-label="收起历史" title="收起历史" onClick={()=>panel("history")}><X/></button></div>
      {Array.from(groups.entries()).map(([key,list])=>{
        const latest=list[list.length-1];
        const images = list.filter((t): t is RenderTask=>!("answer" in t));
        const target = "answer" in latest ? images.find(t=>t.id===latest.taskId) : latest;
        const selected = target || images[images.length-1];
        const version = target && "answer" in latest ? latest.imageIndex : 0;
        const src = selected?.images[version]?.src || selected?.images[0]?.src;
        return <button className="rc-recent" disabled={busy || source.busy} key={key} aria-pressed={activeThread===key}
          onClick={()=>choose(selected,version,key)}>
          {src ? <img src={src} loading="lazy" alt=""/> : selected ? <PanelsTopLeft/> : <MessageSquare/>}
          <span><b>{turnTitle(list[0])}</b><small>{latest.createdAt.slice(5,10)} · {live(selected)?"生成中":selected?.status==="failed"?"失败":list.length+" 轮"}</small></span>
        </button>;
      })}
      {!groups.size && <small>暂无历史对话</small>}
    </aside>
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
            <Result task={t} turn={turns.indexOf(t)+1} active={selectedId===t.id?index:-1} pick={n=>edit(t,n)}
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
        {showImages && (parent || (action==="vision" && pictureCount>0)) && <div className="rc-row">
          {action==="vision" && <small>看图 · {pictureCount} 张</small>}
          {parent && <small>{parent.images[index] ? "已选第 "+(turns.indexOf(parent)+1)+" 轮 · 版本 "+(index+1) : "使用原线稿"}</small>}
          {parent?.images[index] && <button disabled={locked} onClick={()=>setIndex(-1)}><RotateCcw/>{action==="vision"?"只看原稿和素材":"从线稿重做"}</button>}
        </div>}
        {showImages && !!ambiguous.length && <div className="rc-choice" role="alert">同名素材，请选择
          {ambiguous[0][1].map(a=><button key={a.id} onClick={()=>toggle(a)}><img alt="" src={a.thumbnailUrl || a.url}/>{a.name}</button>)}
          <button onClick={()=>setIgnored(old=>[...old,...ambiguous[0][1].map(a=>a.id)])}>本次不用</button></div>}
        {showImages && !!replaced.length && <small>将替换：{replaced.join("、")}</small>}
        {compact && showImages && !pending && pictures}
        <div className="rc-input">
          {mention && <div className="rc-mentions">
            {options.map(a=><button key={a.id} onClick={()=>insert(a)}><img alt="" src={a.thumbnailUrl||a.url}/>{a.name}<small>{a.category}</small></button>)}
            {!options.length && <small>没有匹配的素材</small>}
            <button onClick={()=>setCursor(0)}>关闭</button>
          </div>}
          <textarea aria-label="渲染要求" ref={input} rows={1} maxLength={3600} disabled={busy}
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
    <aside className="rc-library">
      <div className="rc-row"><h2>素材库</h2>
        <button aria-label="收起素材库" title="收起素材库" onClick={()=>panel("library")}><X/></button></div>
      <label className="rc-search"><Search/><input placeholder="搜索名称、编号或标签" value={query} onChange={e=>setQuery(e.target.value)}/></label>
      <div className="rc-cats">{Array.from(new Set(["全部","收藏",...RENDER_CATEGORIES,...catalog.map(a=>a.category)])).map(c=>
        <button aria-pressed={category===c} key={c} onClick={()=>setCategory(c)}>{c}</button>)}</div>
      <div className="rc-grid">
        {showing.map(a=><div key={a.id}>
          <button className="rc-pick" aria-pressed={chosen.some(r=>r.key===a.id)} onClick={()=>toggle(a)}>
            <img src={a.thumbnailUrl||a.url} loading="lazy" alt=""/><b title={a.name}>{a.name}</b>
          </button>
          <button className="rc-star" title={a.favorite?"取消收藏":"收藏"} aria-label={(a.favorite?"取消收藏":"收藏")+a.name}
            onClick={()=>void updateRenderAsset(a.id,{favorite:!a.favorite}).then(updated=>setCatalog(prev=>prev.map(x=>x.id===updated.id?updated:x))).catch(e=>setError(errorText(e)))}>
            <Star fill={a.favorite?"#f6b83e":"none"}/></button>
        </div>)}
      </div>
      {!showing.length && <small>{catalogBusy?"加载中…":"暂无匹配素材"}</small>}
      <button className="rc-manage" onClick={()=>{setPane(null);open("advanced");}}><FolderOpen/>管理素材与专业参数</button>
    </aside>
    {saveFile && <div className="rc-overlay"><div className="rc-save" role="dialog" aria-label="保存到素材库">
      <h2>保存到素材库</h2>
      <input aria-label="素材名称" value={name} onChange={e=>setName(e.target.value)}/>
      <select aria-label="素材分类" value={saveCategory} onChange={e=>setSaveCategory(e.target.value)}>{RENDER_CATEGORIES.map(c=><option key={c}>{c}</option>)}</select>
      <label><input type="checkbox" checked={favorite} onChange={e=>setFavorite(e.target.checked)}/> 同时收藏</label>
      {error && <p className="rc-error">{error}</p>}
      <div className="rc-row"><button disabled={busy} onClick={()=>setSaveFile(null)}>取消</button>
      <button className="rc-send" disabled={busy||!name.trim()} onClick={()=>void saveAsset()}>保存</button></div>
    </div></div>}
  </div>;
}

function matchesHasId(matches: Map<string, RenderAsset[]>,id: string) {
  return Array.from(matches.values()).some(items=>items.some(item=>item.id===id));
}
