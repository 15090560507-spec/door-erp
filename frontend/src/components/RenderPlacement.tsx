import { useEffect, useRef, useState, type PointerEvent } from "react";
import { Check, X } from "lucide-react";
import type { ReferenceRegion } from "@/lib/renderApi";

export type Placement = { key: string; src: string; thumb: string; label: string; number: number; region?: ReferenceRegion };

export default function RenderPlacement({item, close, save}: {
  item: Placement; close(): void; save(box?: ReferenceRegion): void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const drag = useRef<{x:number;y:number;pointer:number} | null>(null);
  const [box,setBox] = useState(item.region);
  const [failed,setFailed] = useState(false);
  useEffect(()=>{
    const node = dialog.current!;
    node.showModal();
    return ()=>node.close();
  },[]);
  function point(e: PointerEvent<HTMLDivElement>) {
    const rect = e.currentTarget.getBoundingClientRect();
    const unit = (n:number) => Math.max(0,Math.min(1000,Math.round(n*1000)));
    return {x:unit((e.clientX-rect.left)/rect.width), y:unit((e.clientY-rect.top)/rect.height)};
  }
  function move(e: PointerEvent<HTMLDivElement>) {
    const start = drag.current;
    if (!start || start.pointer!==e.pointerId) return;
    const {x,y} = point(e);
    setBox([Math.min(start.x,x),Math.min(start.y,y),Math.max(start.x,x),Math.max(start.y,y)]);
  }
  const valid = box && box[2]-box[0]>=6 && box[3]-box[1]>=6;
  return <dialog className="rc-placement" ref={dialog} aria-label="框选参考位置" onCancel={close}>
    <div className="rc-row"><img src={item.thumb} alt="参考图"/>
      <b>图{item.number} · {item.label}</b><span className="rc-spacer"/>
      <button title="关闭" aria-label="关闭定位" onClick={close}><X/></button></div>
    <div className="rc-place-stage">
      {failed ? <p>线稿加载失败，请重新选择。</p> : <div className="rc-place-image"
        onPointerDown={e=>{
          if (!e.isPrimary || e.button!==0) return;
          e.currentTarget.setPointerCapture(e.pointerId);
          drag.current={...point(e),pointer:e.pointerId};
        }}
        onPointerMove={move} onPointerUp={e=>{if(e.isPrimary){move(e);drag.current=null;}}}
        onPointerCancel={()=>{drag.current=null;setBox(item.region);}}>
        <img src={item.src} alt="定位线稿" draggable={false} onError={()=>setFailed(true)}/>
        {box && <span style={{left:box[0]/10+"%",top:box[1]/10+"%",
          width:(box[2]-box[0])/10+"%",height:(box[3]-box[1])/10+"%"}}/>}
      </div>}
    </div>
    <div className="rc-row">
      <button onClick={()=>save()}>恢复自动匹配</button><span className="rc-spacer"/>
      <button className="rc-place-apply" disabled={!valid || failed} onClick={()=>save(box)}><Check/>应用范围</button>
    </div>
  </dialog>;
}
