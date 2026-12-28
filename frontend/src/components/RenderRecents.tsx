"use client";

import { useEffect, useRef, useState } from "react";
import { Ellipsis, ListChecks, LoaderCircle, MessageSquare, PanelLeftClose, PanelsTopLeft,
  Pencil, Pin, PinOff, Search, Trash2, X } from "lucide-react";
import { changeRenderConversations, type ConversationPatch, type RenderConversation } from "@/lib/renderApi";

type Props = {
  rows: RenderConversation[];
  active: string;
  opening: string;
  locked: boolean;
  loading: boolean;
  failed: boolean;
  retry(): void;
  close(): void;
  pick(id: string): void;
  change(ids: Set<string>, patch: ConversationPatch): void;
};
type Form = { ids:string[]; label:string; deleting:boolean };
type Operation = { ids:string[]; patch:ConversationPatch };
const PAGE_SIZE = 60;

function thumbnail(src: string) {
  // The render store creates these JPEGs alongside the original large files.
  if (src?.startsWith("/api/render/files/thumbs/")) return src;
  const result = src?.match(/^\/api\/render\/files\/results\/([a-f0-9]{32})\.\w+$/i);
  return result ? "/api/render/files/thumbs/"+result[1]+".jpg" : "";
}

export default function RenderRecents({rows,active,opening,locked,loading,failed,retry,close,pick,change}:Props) {
  const [menu,setMenu] = useState("");
  const [form,setForm] = useState<Form>();
  const [name,setName] = useState("");
  const [query,setQuery] = useState("");
  const [onlyFailed,setOnlyFailed] = useState(false);
  const [limit,setLimit] = useState(PAGE_SIZE);
  const list = useRef<HTMLDivElement>(null);
  const [selected,setSelected] = useState<Set<string> | null>(null);
  const [saving,setSaving] = useState<Operation>();
  const [failure,setFailure] = useState<Operation>();
  const dialog = useRef<HTMLDialogElement>(null);
  const currentChange = useRef(change);
  useEffect(()=>{currentChange.current=change;},[change]);
  useEffect(()=>{
    if (form) dialog.current?.showModal();
  },[form]);
  useEffect(()=>{
    if (!menu) return;
    const outside=(e:PointerEvent)=>{ if (!(e.target as Element).closest(".rc-more")) setMenu(""); };
    const escape=(e:KeyboardEvent)=>{ if (e.key==="Escape") setMenu(""); };
    document.addEventListener("pointerdown",outside);
    document.addEventListener("keydown",escape);
    return ()=>{document.removeEventListener("pointerdown",outside);document.removeEventListener("keydown",escape);};
  },[menu]);

  async function save(op:Operation) {
    if (saving || locked) return;
    setMenu("");setForm(undefined);setFailure(undefined);setSaving(op);
    try {
      await changeRenderConversations(op.ids,op.patch);
      currentChange.current(new Set(op.ids),op.patch);
      setSelected(null);setOnlyFailed(false);
    } catch {
      setFailure(op);
    } finally {setSaving(undefined);}
  }
  const filter = query.trim().toLowerCase();
  const shown = rows.filter(r=>(!onlyFailed || r.status==="failed") &&
    (!filter || [r.title,r.name,r.updatedAt.slice(0,10)].some(s=>s?.toLowerCase().includes(filter))));
  // Limit DOM work, not the search or the selection across all matching rows.
  const pinned = shown.filter(r=>r.pinned).slice(0,limit);
  const recent = shown.filter(r=>!r.pinned).slice(0,limit-pinned.length);
  const checked = selected ? shown.filter(r=>selected.has(r.id)) : [];
  const ids = checked.map(r=>r.id);
  const allPinned = checked.every(r=>r.pinned);
  const disabled = locked || !!saving;
  const deleting = saving && !saving.patch ? new Set(saving.ids) : null;

  function resetFilterView() {
    list.current?.scrollTo(0,0);
    setLimit(PAGE_SIZE);
    if (selected) setSelected(new Set());
    setFailure(undefined);
  }

  function row(item: RenderConversation) {
    const {id,status,src,count,updatedAt}=item;
    const label=item.name || item.title;
    const thumb=thumbnail(src);
    const pending=status==="pending" || status==="running";
    const contents = <>
      {opening===id ? <LoaderCircle className="animate-spin"/> : thumb ?
        <img src={thumb} loading="lazy" decoding="async" fetchPriority="low" alt="" onError={e=>{e.currentTarget.hidden=true;}}/> :
        status?<PanelsTopLeft/>:<MessageSquare/>}
      <span><b>{label}</b><small>{updatedAt.slice(5,10)} · {pending?"生成中":status==="failed"?"失败":count+" 轮"}</small></span>
    </>;
    return <div key={id} className="rc-thread">
      {selected ? <label className="rc-recent" title={label}>
        <input type="checkbox" aria-label={"选择对话："+label} checked={selected.has(id)} disabled={disabled}
          onChange={e=>{
            const next=new Set(selected);
            if (e.target.checked) next.add(id); else next.delete(id);
            setSelected(next);setFailure(undefined);
          }}/>{contents}
      </label> : <>
        <button className="rc-recent" disabled={locked || deleting?.has(id)} title={label} aria-pressed={active===id} onClick={()=>pick(id)}>
          {contents}
        </button>
        <div className="rc-more">
          <button aria-label={"对话选项："+label} title="对话选项" aria-expanded={menu===id} disabled={disabled || !!opening}
            onClick={e=>{
              const el=e.currentTarget;
              const bottom=el.closest(".rc-thread-list")!.getBoundingClientRect().bottom;
              el.parentElement!.dataset.up=String(bottom-el.getBoundingClientRect().bottom<126);
              setMenu(menu===id?"":id);
            }}><Ellipsis/></button>
          {menu===id && <div className="rc-menu">
            <button onClick={()=>void save({ids:[id],patch:{pinned:!item.pinned}})}>{item.pinned?<PinOff/>:<Pin/>}{item.pinned?"取消置顶":"置顶"}</button>
            <button onClick={()=>{setName(label.slice(0,80));setForm({ids:[id],label,deleting:false});setMenu("");}}><Pencil/>重命名</button>
            <button className="rc-danger" onClick={()=>{setForm({ids:[id],label,deleting:true});setMenu("");}}><Trash2/>删除</button>
          </div>}
        </div>
      </>}
    </div>;
  }
  return <>
    <aside className="rc-history" id="render-history" aria-label="对话历史">
      <div className="rc-row rc-history-title">
        <h2>{selected ? "已选 "+ids.length+" 条" : "最近对话"}</h2><span className="rc-spacer"/>
        <button title={selected?"退出多选":"多选对话"} aria-label={selected?"退出多选":"多选对话"}
          disabled={disabled || !!opening || !rows.length} aria-pressed={!!selected}
          onClick={()=>{setSelected(selected?null:new Set());setOnlyFailed(false);setFailure(undefined);}}>
          {selected?<X/>:<ListChecks/>}
        </button>
        <button aria-label="收起历史" title="收起历史" onClick={close}><PanelLeftClose/></button>
      </div>
      <label className="rc-search"><Search/><input type="search" aria-label="搜索对话" placeholder="搜索对话"
        value={query} disabled={!!saving} onChange={e=>{setQuery(e.target.value);resetFilterView();}}/></label>
      {selected && <div className="rc-batch">
        <label><input type="checkbox" disabled={disabled || !shown.length} checked={!!ids.length && ids.length===shown.length}
          onChange={e=>setSelected(new Set(e.target.checked?shown.map(r=>r.id):[]))}/>全选</label>
        <label><input type="checkbox" checked={onlyFailed} disabled={disabled}
          onChange={e=>{setOnlyFailed(e.target.checked);resetFilterView();}}/>仅失败</label>
        <span className="rc-spacer"/>
        <button aria-label={allPinned && ids.length?"批量取消置顶":"批量置顶"} title={allPinned && ids.length?"取消置顶":"置顶"}
          disabled={disabled || !ids.length} onClick={()=>void save({ids,patch:{pinned:!allPinned}})}>
          {allPinned && ids.length?<PinOff/>:<Pin/>}
        </button>
        <button className="rc-danger" aria-label="批量删除" title="删除所选对话" disabled={disabled || !ids.length}
          onClick={()=>setForm({ids,label:checked[0].name || checked[0].title,deleting:true})}><Trash2/></button>
      </div>}
      {saving && <div role="status" className="rc-row"><LoaderCircle className="animate-spin"/>{saving.patch?"正在更新":"正在删除"} {saving.ids.length} 条对话</div>}
      {failure && <div role="alert" className="rc-row rc-error">未确认保存结果
        <button disabled={locked} onClick={()=>void save(failure)}>重试</button>
        <button aria-label="关闭对话提示" onClick={()=>setFailure(undefined)}><X/></button></div>}
      <div className="rc-thread-list" ref={list} onScroll={e=>{
        if (menu) setMenu("");
        const el=e.currentTarget;
        if (limit<shown.length && el.scrollHeight-el.scrollTop-el.clientHeight<320) setLimit(limit+PAGE_SIZE);
      }}>
        {!!pinned.length && <h3>已置顶</h3>}
        {pinned.map(row)}
        {!!pinned.length && !!recent.length && <h3>最近</h3>}
        {recent.map(row)}
        {loading && <div role="status" aria-label="加载对话" className="rc-skeleton"><i/><i/><i/><i/></div>}
        {failed && <button onClick={retry}>历史加载失败，重试</button>}
        {!loading && !failed && !shown.length && <small>{rows.length?"没有匹配的对话":"暂无历史对话"}</small>}
      </div>
    </aside>
    {form && <dialog className="rc-history-dialog" aria-labelledby="history-action" ref={dialog} onCancel={()=>setForm(undefined)}>
      <form className="rc-save" onSubmit={e=>{
        e.preventDefault();void save({ids:form.ids,patch:form.deleting?null:{name:name.trim()}});
      }}>
        <h2 id="history-action">{!form.deleting?"重命名对话":form.ids.length>1?"删除 "+form.ids.length+" 条对话？":"删除对话？"}</h2>
        {form.deleting ? <>
          {form.ids.length===1 && <b title={form.label}>{form.label}</b>}
          <p>只从你的最近对话中移除，保留 ERP 共享图纸和渲染文件。</p>
        </> : <input autoFocus aria-label="对话名称" onFocus={e=>e.target.select()} value={name} maxLength={80} onChange={e=>setName(e.target.value)}/>}
        <div className="rc-row"><button type="button" onClick={()=>setForm(undefined)}>取消</button>
          <button className={form.deleting?"rc-confirm-delete":"rc-send"} disabled={disabled || (!form.deleting && !name.trim())}>{form.deleting?"确认删除":"保存"}</button></div>
      </form>
    </dialog>}
  </>;
}
