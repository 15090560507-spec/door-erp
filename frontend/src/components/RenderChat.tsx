"use client";

import { useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { ArrowUp, AtSign, BookImage, Check, Download, FolderOpen, History, ImagePlus,
  LoaderCircle, Paperclip, Plus, Search, Settings2, SlidersHorizontal, Star, X, FileBox, PanelsTopLeft, RotateCcw } from "lucide-react";
import { downloadFileFromUrl } from "@/lib/api";
import { createRenderTask, getRenderTask, listRenderAssets, RENDER_CATEGORIES, updateRenderAsset,
  uploadRenderAsset, type RenderAsset, type RenderModelConfig, type RenderReferenceBindings,
  type RenderReferenceRole as Role, type RenderTask, type RenderTaskFile } from "@/lib/renderApi";
import { renderCategoryRole } from "@/lib/renderAssetCategories";
import { matchAssets, searchAssets } from "@/lib/renderMentions";
import { restoreRenderHistory } from "@/lib/renderHistory";
import type { TaskItem } from "@/lib/types";

type Dialog = "source" | "settings" | "advanced";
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

export default function RenderChat({ source, drawing, tasks, setTasks, configs, configId, selectConfig, open, dialog, preview, message, dismiss }: Props) {
  const [catalog, setCatalog] = useState<RenderAsset[]>([]);
  const [catalogBusy, setCatalogBusy] = useState(true);
  const [pane, setPane] = useState<"history" | "library" | null>(null);
  const [hideHistory, setHideHistory] = useState(false);
  const [hideLibrary, setHideLibrary] = useState(false);
  const [category, setCategory] = useState("全部");
  const [query, setQuery] = useState("");
  const [text, setText] = useState("");
  const [cursor, setCursor] = useState(0);
  const [refs, setRefs] = useState<RefItem[]>([]);
  const [ignored, setIgnored] = useState<string[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [index, setIndex] = useState(0);
  const [size, setSize] = useState("2k");
  const [count, setCount] = useState(1);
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
  const config = configs.find(c => c.id === configId && c.enabled);
  const groups = new Map<string, RenderTask[]>();
  for (const t of tasks) {
    const key = thread(t);
    if (!groups.has(key)) groups.set(key,[]);
    groups.get(key)!.unshift(t);
  }
  const turns = parent ? groups.get(thread(parent)) || [] : [];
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
    if (scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight;
  },[selectedId, pending]);

  function choose(task?: RenderTask, version=0) {
    setSelectedId(task?.id || "");
    setIndex(version);
    setRefs(task ? refsFor(task) : []);
    setText(task?.status === "failed" ? title(task) : "");
    setIgnored([]);setError("");dismiss();setPane(null);setCursor(0);
    if (task) {
      if (configs.some(c=>c.id === task.modelConfigId && c.enabled)) selectConfig(task.modelConfigId);
      setSize(task.size === "4k" || task.size === "1k" ? task.size : "2k");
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
  async function send() {
    if (locked || catalogBusy) return;
    if (!hasLine) return open("source");
    if (!config || !config.hasApiKey) return open("settings");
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
        chat:{parentId:parent?.id || "",imageIndex:parent?.images[index] ? index : -1,referenceOrder},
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
      <h1>对话渲染</h1>
      <button title="新建对话" aria-label="新建对话" disabled={busy || source.busy} onClick={()=>choose()}><Plus/></button>
      <span className="rc-spacer"/>
      <select aria-label="图片模型" value={configId} onChange={e=>selectConfig(e.target.value)}>
        <option value="">选择图片模型</option>
        {configs.filter(c=>c.enabled).map(c=><option key={c.id} value={c.id}>{c.name || c.model}</option>)}
      </select>
      <button title="模型设置" aria-label="模型设置" onClick={()=>open("settings")}><Settings2/></button>
      <button title="专业工具与历史记录" aria-label="专业工具与历史记录" onClick={()=>open("advanced")}><SlidersHorizontal/></button>
      <button title="素材库" aria-label="素材库" onClick={()=>panel("library")}><BookImage/><span>素材库</span></button>
    </header>
    {pane && <button className="rc-shade" aria-label="关闭侧栏" onClick={()=>setPane(null)}/>}
    <aside className="rc-history">
      <div className="rc-row"><h2>最近对话</h2><button aria-label="收起历史" title="收起历史" onClick={()=>panel("history")}><X/></button></div>
      {Array.from(groups.entries()).map(([key,list])=>{
        const latest=list[list.length-1];
        return <button className="rc-recent" disabled={busy || source.busy} key={key} aria-pressed={!!parent && thread(parent)===key}
          onClick={()=>choose(latest)}>
          {latest.images[0]?.src ? <img src={latest.images[0].src} loading="lazy" alt=""/> : <PanelsTopLeft/>}
          <span><b>{title(list[0])}</b><small>{latest.createdAt.slice(5,10)} · {live(latest)?"生成中":latest.status==="failed"?"失败":list.length+" 轮"}</small></span>
        </button>;
      })}
      {!groups.size && <small>暂无历史对话</small>}
    </aside>
    <main>
      <div className="rc-turns" ref={scroll}>
        {!turns.length && <div className="rc-start">
          {source.busy ? <p>正在提取线稿…</p> : hasLine ? <>
            <Photo file={source.file} url={source.url} name="结构线稿" preview={preview}/>
            <div className="rc-row"><strong>{drawing?.project || drawing?.customer || source.file?.name || "结构线稿"}</strong>
              <button onClick={()=>open("source")}>更换线稿</button></div>
            {order && <p>{order}</p>}
          </> : <>
            <button className="rc-drop" onClick={()=>upload.current?.click()}><ImagePlus/><strong>上传门体线稿</strong></button>
            <div className="rc-row"><button onClick={()=>open("source","task")}><FolderOpen/>关联图纸</button>
              <button onClick={()=>open("source","dxf")}><FileBox/>DXF</button>
              <button onClick={()=>open("source","upload")}>订货单</button></div>
          </>}
        </div>}
        {turns.map((t,i)=><article key={t.id}>
          <div className="rc-request">
            {t.chat?.parentId && <small>基于{t.chat.imageIndex<0?"原线稿":"第 "+(turns.findIndex(o=>o.id===t.chat!.parentId)+1)+" 轮 · 版本 "+(t.chat.imageIndex+1)}</small>}
            <div className="rc-thumbs">
              <Photo url={t.files.find(f=>f.role==="line_art")?.url} name="结构线稿" preview={preview}/>
              {t.chat && t.chat.imageIndex>=0 && <Photo url={turns.find(o=>o.id===t.chat!.parentId)?.images[t.chat.imageIndex]?.src} name="修改底图" preview={preview}/>}
              {refsFor(t).map(r=>{const a=assetById.get(r.key);return <Photo key={r.key} url={a?.url || r.stored?.url} name={a?.name || r.stored?.originalName || "附件"} preview={preview}/>;})}
            </div>
            <p>{title(t)}</p>
          </div>
          {live(t) ? <p className="rc-row"><LoaderCircle className="animate-spin"/>正在生成效果图…</p> :
            t.status==="failed" ? <p className="rc-error">{t.errorMessage || "生成失败"}</p> :
            <div className="rc-results">{t.images.map((image,n)=><figure key={image.id}>
              <Photo url={image.src} name={"第"+(i+1)+"轮版本"+(n+1)} preview={preview}/>
              <figcaption className="rc-row"><small>第 {i+1} 轮 · 版本 {n+1}</small>
                <button aria-pressed={t.id===selectedId && index===n} disabled={busy} onClick={()=>choose(t,n)}>
                  {t.id===selectedId && index===n ? <><Check/>当前底图</> : "继续修改"}</button>
                <button title="下载效果图" aria-label="下载效果图" onClick={()=>void downloadFileFromUrl(image.src,"效果图-"+image.id+".png").catch(e=>setError(errorText(e)))}><Download/></button>
              </figcaption>
            </figure>)}</div>}
        </article>)}
      </div>
      <div className="rc-compose">
        {(error || message) && <div className="rc-row rc-error" role="status">{error || message}<button aria-label="关闭提示" onClick={()=>{setError("");dismiss();}}><X/></button></div>}
        {parent && <div className="rc-row"><small>{parent.images[index] ? "续改第 "+(turns.indexOf(parent)+1)+" 轮 · 版本 "+(index+1) : "使用原线稿"}</small>
          {parent.images[index] && <button onClick={()=>setIndex(-1)}><RotateCcw/>从线稿重做</button>}</div>}
        {!!ambiguous.length && <div className="rc-choice" role="alert">同名素材，请选择
          {ambiguous[0][1].map(a=><button key={a.id} onClick={()=>toggle(a)}><img alt="" src={a.thumbnailUrl || a.url}/>{a.name}</button>)}
          <button onClick={()=>setIgnored(old=>[...old,...ambiguous[0][1].map(a=>a.id)])}>本次不用</button></div>}
        {!!replaced.length && <small>将替换：{replaced.join("、")}</small>}
        {chosen.length>0 && <div className="rc-chips">{chosen.map((r,position)=>{
          const a = r.assetId && assetById.get(r.assetId);
          const label = (a && a.name) || r.file?.name || r.stored?.originalName || "失效素材";
          return <div key={r.key} className="rc-chip">
            <div className="rc-number"><Photo url={(a && a.url)||r.stored?.url} file={r.file} name={label} preview={preview}/>
              <span>图{position+(parent?.images[index]?3:2)}</span></div>
            <div><b title={label}>{label}</b>
              <select aria-label={label+"作用部件"} value={r.role} onChange={e=>setRefs(chosen.map(x=>x.key===r.key?{...r,role:e.target.value as Role}:x))}>
                {roleKeys.map(k=><option key={k} value={k}>{roles[k]}</option>)}
              </select>
            </div>
            {r.file && <button title="保存到素材库" aria-label="保存到素材库" onClick={()=>{setSaveFile(r.file!);setName(label.replace(/\.[^.]+$/,""));setSaveCategory(RENDER_CATEGORIES.includes(category)?category:"门扇款式");}}><Star/></button>}
            <button aria-label={"移除"+label} title="移除" onClick={()=>remove(r.key)}><X/></button>
          </div>;
        })}</div>}
        <div className="rc-input">
          {mention && <div className="rc-mentions">
            {options.map(a=><button key={a.id} onClick={()=>insert(a)}><img alt="" src={a.thumbnailUrl||a.url}/>{a.name}<small>{a.category}</small></button>)}
            {!options.length && <small>没有匹配的素材</small>}
            <button onClick={()=>setCursor(0)}>关闭</button>
          </div>}
          <textarea aria-label="渲染要求" ref={input} rows={2} maxLength={3600} disabled={busy}
            placeholder={parent?"例如：仅换成 3 号色，保留拉手和门框":"例如：2.5号色，XZ-802，铜门直丝拉丝，白色背景"}
            value={text} onChange={e=>{setText(e.target.value);setCursor(e.target.selectionStart);setError("");}}
            onSelect={e=>setCursor(e.currentTarget.selectionStart)}
            onKeyDown={e=>{
              if(e.nativeEvent.isComposing)return;
              if(e.key==="Escape")setCursor(0);
              if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();if(mention){if(options.length===1)insert(options[0]);}else void send();}
            }}/>
          <div className="rc-row">
            <input ref={upload} hidden type="file" accept="image/*" multiple aria-label="上传图片" onChange={e=>{attach(Array.from(e.target.files||[]),!hasLine);e.target.value="";}}/>
            <button title={hasLine?"临时参考图":"上传线稿"} aria-label={hasLine?"临时参考图":"上传线稿"} onClick={()=>upload.current?.click()} disabled={locked}><Paperclip/><span>{hasLine?"临时参考图":"线稿"}</span></button>
            <button title="引用素材" aria-label="引用素材" onClick={()=>insert()}><AtSign/></button>
            <span className="rc-spacer"/>
            <select aria-label="清晰度" value={size} onChange={e=>setSize(e.target.value)}>{["1k","2k","4k"].map(s=><option key={s} value={s}>{s.toUpperCase()}</option>)}</select>
            <select aria-label="生成数量" value={count} onChange={e=>setCount(+e.target.value)}><option value="1">1 张</option><option value="2">2 张</option></select>
            <button className="rc-send" aria-label="发送生成" title="发送生成" onClick={()=>void send()} disabled={locked||!!ambiguous.length||catalogBusy||!!mention}>
              {busy||pending?<LoaderCircle className="animate-spin"/>:<ArrowUp/>}</button>
          </div>
        </div>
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
