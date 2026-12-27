"use client";

import { useEffect, useState } from "react";
import { Ellipsis, MessageSquare, PanelsTopLeft, Pencil, Pin, PinOff, Trash2, X } from "lucide-react";
import { changeRenderConversation, type RenderConversation } from "@/lib/renderApi";

type Props = {
  rows: RenderConversation[];
  active: string;
  locked: boolean;
  loading: boolean;
  failed: boolean;
  retry(): void;
  close(): void;
  pick(id: string): void;
  change(id: string, patch: Partial<RenderConversation> | null): void;
};

export default function RenderRecents({rows,active,locked,loading,failed,retry,close,pick,change}:Props) {
  const [menu, setMenu] = useState("");
  const [form, setForm] = useState<{row:RenderConversation; deleting:boolean}>();
  const [name,setName] = useState("");
  const [saving,setSaving] = useState(false);
  const [error,setError] = useState("");
  useEffect(()=>{
    if (!menu && !form) return;
    const outside=(e:PointerEvent)=>{ if (!(e.target as Element).closest(".rc-more")) setMenu(""); };
    const escape=(e:KeyboardEvent)=>{ if (e.key==="Escape" && !saving) {setMenu("");setForm(undefined);} };
    document.addEventListener("pointerdown",outside);
    document.addEventListener("keydown",escape);
    return ()=>{document.removeEventListener("pointerdown",outside);document.removeEventListener("keydown",escape);};
  },[menu,form,saving]);
  async function save(id:string,patch:{pinned?:boolean;name?:string}|null) {
    if (saving || locked) return;
    setSaving(true);setError("");setMenu("");
    try {
      await changeRenderConversation(id,patch);
      change(id,patch);setForm(undefined);
    } catch {setError("对话更新失败，请重试");}
    finally {setSaving(false);}
  }
  const pinned = rows.filter(r=>r.pinned);
  const recent = rows.filter(r=>!r.pinned);
  function row(item: RenderConversation) {
    const {id,pinned,status,src,count,updatedAt}=item;
    const label=item.name || item.title;
    return <div key={id} className="rc-thread">
      <button className="rc-recent" disabled={locked || saving} title={label} aria-pressed={active===id} onClick={()=>pick(id)}>
        {src?<img src={src} loading="lazy" alt=""/>:status?<PanelsTopLeft/>:<MessageSquare/>}
        <span><b>{label}</b><small>{updatedAt.slice(5,10)} · {status==="pending" || status==="running"?"生成中":status==="failed"?"失败":count+" 轮"}</small></span>
      </button>
      <div className="rc-more">
        <button aria-label={"对话选项："+label} title="对话选项" aria-expanded={menu===id} disabled={locked || saving}
          onClick={()=>{setError("");setMenu(menu===id?"":id);}}><Ellipsis/></button>
        {menu===id && <div className="rc-menu">
          <button onClick={()=>void save(id,{pinned:!pinned})}>{pinned?<PinOff/>:<Pin/>}{pinned?"取消置顶":"置顶"}</button>
          <button onClick={()=>{setName(label.slice(0,80));setForm({row:item,deleting:false});setMenu("");}}><Pencil/>重命名</button>
          <button className="rc-danger" onClick={()=>{setForm({row:item,deleting:true});setMenu("");}}><Trash2/>删除</button>
        </div>}
      </div>
    </div>;
  }
  return <>
    <aside className="rc-history">
      <div className="rc-row"><h2>{pinned.length?"已置顶":"最近对话"}</h2><button aria-label="收起历史" title="收起历史" onClick={close}><X/></button></div>
      {pinned.map(row)}
      {!!pinned.length && <h2>最近对话</h2>}
      {recent.map(row)}
      {loading && <div role="status" aria-label="加载对话" className="rc-skeleton"><i/><i/><i/><i/></div>}
      {failed && <button onClick={retry}>历史加载失败，重试</button>}
      {!loading && !failed && !rows.length && <small>暂无历史对话</small>}
      {error && !form && <p className="rc-error">{error}</p>}
    </aside>
    {form && <div className="rc-overlay">
      <form role="dialog" aria-modal="true" className="rc-save" onSubmit={e=>{
        e.preventDefault();void save(form.row.id,form.deleting?null:{name:name.trim()});
      }}>
        <h2>{form.deleting?"删除对话？":"重命名对话"}</h2>
        {form.deleting ? <p>从我的最近对话中删除「{form.row.name||form.row.title}」。ERP 共享图纸和渲染文件会保留。</p> :
          <input autoFocus aria-label="对话名称" onFocus={e=>e.target.select()} value={name} maxLength={80} onChange={e=>setName(e.target.value)}/>}
        {error && <p className="rc-error">{error}</p>}
        <div className="rc-row"><button type="button" disabled={saving} onClick={()=>{setForm(undefined);setError("");}}>取消</button>
          <button className={form.deleting?"rc-danger":"rc-send"} disabled={locked || saving || (!form.deleting && !name.trim())}>{form.deleting?"确认删除":"保存"}</button></div>
      </form>
    </div>}
  </>;
}
