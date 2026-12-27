"use client";

import {useEffect,useRef,useState,type PointerEvent} from "react";
import {ArrowUp,ArrowUpRight,Brush,Circle,Download,Eraser,Expand,Hand,Images,Maximize2,
  MessageSquarePlus,Minimize2,PenLine,Redo2,ScanLine,Share,Square,Trash2,Undo2,X,WandSparkles} from "lucide-react";
import {asPng,canvasOf,clearMatte,paint,type Stroke} from "@/lib/renderSelection";
import {renderOptions} from "@/lib/renderIntent";
import type {RenderTask} from "@/lib/renderApi";
import "./renderStudio.css";

export type StudioItem={src:string; title:string; task?:RenderTask; version?:number};
export type StudioEdit={item:StudioItem; text:string; mask?:Blob};
type Tool=Stroke["kind"]|"pan";
const tools=[
  ["pan","移动",Hand],["brush","涂选",Brush],["rect","矩形选区",Square],["oval","椭圆选区",Circle],
  ["eraser","擦除选区",Eraser],["pen","标注",PenLine],["arrow","箭头",ArrowUpRight],["note","添加评论",MessageSquarePlus],
] as const;
type Draft={marks:Stroke[];redo:Stroke[];text:string};
const empty:Draft={marks:[],redo:[],text:""};
type Props={items:StudioItem[];start:number;locked:boolean;close():void;submit(change:StudioEdit):Promise<void>};

export default function RenderStudio({items,start,locked,close,submit}:Props) {
  const dialog=useRef<HTMLDialogElement>(null);
  const stage=useRef<HTMLDivElement>(null);
  const photo=useRef<HTMLImageElement>(null);
  const layer=useRef<HTMLCanvasElement>(null);
  const rail=useRef<HTMLDivElement>(null);
  const stroke=useRef<Stroke|null>(null);
  const pan=useRef<{x:number;y:number}|null>(null);
  const wheel=useRef(-Infinity);
  const [index,setIndex]=useState(start);
  const [drafts,setDrafts]=useState<Record<number,Draft>>({});
  const draft=drafts[index] || empty;
  const {marks,redo,text}=draft;
  const item=items[index];
  const [tool,setTool]=useState<Tool>("pan");
  const [size,setSize]=useState(24);
  const [color,setColor]=useState("#e44545");
  const [zoom,setZoom]=useState(0);
  const [focus,setFocus]=useState(false);
  const [hideRail,setHideRail]=useState(false);
  const [dimensions,setDimensions]=useState({w:0,h:0});
  const [box,setBox]=useState({w:1,h:1});
  const [error,setError]=useState("");
  const [pending,setPending]=useState(false);
  const [exporting,setExporting]=useState<"size"|"matte"|null>(null);
  const [outputWidth,setOutputWidth]=useState(0);
  const [tolerance,setTolerance]=useState(24);
  const exportPreview=useRef<HTMLCanvasElement>(null);
  const {w,h}=dimensions;
  const scale=zoom || Math.min(box.w/w,box.h/h);
  const outputHeight=Math.round(outputWidth*h/w);
  const ready=!!w && !pending;
  const options=renderOptions(text);
  const noteText=marks.map((s,i)=>s.note && "评论"+(i+1)+"（左起"+Math.round(s.points[0].x*100/w)+"%，上起"+
    Math.round(s.points[0].y*100/h)+"%）："+s.note).filter(Boolean).join("\n");
  const request=[text.trim(),noteText].filter(Boolean).join("\n");
  function update(patch:Partial<Draft>) {
    setDrafts(old=>({...old,[index]:{...(old[index]||empty),...patch}}));
  }
  function move(n:number) {
    if (pending || stroke.current || pan.current || n<0 || n>=items.length || n===index) return;
    setIndex(n);setZoom(0);setError("");setDimensions({w:0,h:0});setExporting(null);
  }
  function undo(reverse=false) {
    if (reverse && redo.length) update({marks:[...marks,redo[0]],redo:redo.slice(1)});
    if (!reverse && marks.length) update({marks:marks.slice(0,-1),redo:[marks[marks.length-1],...redo]});
  }
  useEffect(()=>{
    const node=dialog.current!;
    node.showModal();
    const old=document.body.style.overflow;
    document.body.style.overflow="hidden";
    const observer=new ResizeObserver(([entry])=>setBox({w:entry.contentRect.width,h:entry.contentRect.height}));
    observer.observe(stage.current!);
    return ()=>{observer.disconnect();node.close();document.body.style.overflow=old;};
  },[]);
  useEffect(()=>{rail.current?.children[index]?.scrollIntoView({block:"nearest",inline:"nearest"});},[index,hideRail,focus]);
  useEffect(()=>{
    if (layer.current && w) paint(layer.current,marks);
  },[marks,w,h]);
  useEffect(()=>{
    if (!exporting || !exportPreview.current || !photo.current) return;
    const canvas=exportPreview.current;
    const factor=Math.min(1,540/Math.max(w,h));
    canvas.width=Math.max(1,Math.round(w*factor));canvas.height=Math.max(1,Math.round(h*factor));
    canvas.getContext("2d")!.drawImage(photo.current,0,0,canvas.width,canvas.height);
    if (exporting==="matte") {
      try {clearMatte(canvas,tolerance);} catch { /* The full-resolution export reports unsupported backgrounds. */ }
    }
  },[exporting,tolerance,w,h]);
  function point(e:PointerEvent<HTMLCanvasElement>) {
    const rect=e.currentTarget.getBoundingClientRect();
    return {x:Math.max(0,Math.min(w,(e.clientX-rect.left)*w/rect.width)),y:Math.max(0,Math.min(h,(e.clientY-rect.top)*h/rect.height))};
  }
  function begin(e:PointerEvent<HTMLCanvasElement>) {
    if (!ready || !e.isPrimary || e.button!==0) return;
    const node=stage.current!;
    e.currentTarget.setPointerCapture(e.pointerId);
    if (tool==="pan") {pan.current={x:e.clientX+node.scrollLeft,y:e.clientY+node.scrollTop};return;}
    const pen=tool==="pen" || tool==="arrow";
    stroke.current={kind:tool,points:[point(e)],color:pen?color:"#2075f4",width:(pen?Math.max(2,size/6):size)/scale};
    paint(e.currentTarget,[...marks,stroke.current]);
  }
  function draw(e:PointerEvent<HTMLCanvasElement>) {
    if (!e.isPrimary) return;
    const start=pan.current;
    if (start) {stage.current!.scrollTo(start.x-e.clientX,start.y-e.clientY);return;}
    const s=stroke.current;
    if (!s || s.kind==="note") return;
    if (["rect","oval","arrow"].includes(s.kind)) s.points[1]=point(e);
    else s.points.push(point(e));
    paint(e.currentTarget,[...marks,s]);
  }
  function finish(e:PointerEvent<HTMLCanvasElement>) {
    if (!e.isPrimary) return;
    if (e.type==="pointerup") draw(e);
    const s=stroke.current;
    stroke.current=null;pan.current=null;
    if (s && e.type==="pointerup" && (s.kind!=="eraser" || marks.length)) update({marks:[...marks,s],redo:[]});
    else paint(e.currentTarget,marks);
  }
  async function save(share=false,annotated=false) {
    setError("");setPending(true);
    try {
      const canvas=canvasOf(exporting?outputWidth:w,exporting?outputHeight:h);
      const ctx=canvas.getContext("2d")!;
      ctx.drawImage(photo.current!,0,0,canvas.width,canvas.height);
      if (exporting==="matte") clearMatte(canvas,tolerance);
      if (annotated) {ctx.globalAlpha=.72;ctx.drawImage(layer.current!,0,0);}
      const file=new File([await asPng(canvas)],item.title.replace(/\.[^.]+$/,"")+".png",{type:"image/png"});
      if (share && navigator.canShare?.({files:[file]})) await navigator.share({files:[file]});
      else if (share && navigator.clipboard?.write) {
        await navigator.clipboard.write([new ClipboardItem({"image/png":file})]);setError("图片已复制");
      } else {
        const link=document.createElement("a");
        link.href=URL.createObjectURL(file);link.download=file.name;link.click();
        setTimeout(()=>URL.revokeObjectURL(link.href),1500);
      }
      setExporting(null);
    } catch(e) {if ((e as Error).name!=="AbortError") setError((e as Error).message);}
    finally {setPending(false);}
  }
  async function send() {
    if (locked || !ready || !request) return;
    if (options.error || request.length>3600) return setError(options.error || "请将修改要求精简至 3600 字以内");
    setError("");setPending(true);
    try {
      let mask:Blob|undefined;
      if (marks.length) {
        const canvas=canvasOf(w,h);
        paint(canvas,marks,true);
        mask=await asPng(canvas);
      }
      await submit({item,text:request,mask});
    } catch(e) {setError((e as {userMessage?:string}).userMessage || (e as Error).message);}
    finally {setPending(false);}
  }
  function exportOptions(mode:"size"|"matte") { setError("");setOutputWidth(w);setExporting(mode); }
  return <dialog ref={dialog} className="rs" aria-label="图片编辑" onCancel={e=>{
    e.preventDefault();if(!pending) {if (exporting) setExporting(null);else close();}
  }} onKeyDown={e=>{
    if (exporting || e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement || e.target instanceof HTMLSelectElement) return;
    if (["ArrowUp","ArrowLeft","ArrowRight","ArrowDown"].includes(e.key)) {
      e.preventDefault();move(index+(["ArrowUp","ArrowLeft"].includes(e.key)?-1:1));
    }
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase()==="z"){e.preventDefault();undo(e.shiftKey);}
  }} onWheel={e=>{
    if (exporting || (e.target as Element).closest("textarea, input, select, .rs-tools, .rs-dock") || !e.deltaY) return;
    if (e.ctrlKey || e.metaKey) {setZoom(Math.max(.1,Math.min(4,scale*(e.deltaY>0 ? .9 : 1.1))));return;}
    if (e.timeStamp-wheel.current<240) return;
    wheel.current=e.timeStamp;move(index+Math.sign(e.deltaY));
  }}>
    <div className="rs-top">
      <button title="切换缩略图" aria-label="切换缩略图" onClick={()=>setHideRail(!hideRail)}><Images/><span>图像</span> {index+1}/{items.length}</button>
      <div style={{flex:1}}/>
      <select value={zoom} aria-label="缩放比例" onChange={e=>setZoom(Number(e.target.value))}>
        <option value={0}>适应窗口</option>
        {Array.from(new Set([.25,.5,1,1.5,2,3,4,zoom])).filter(Boolean).map(n=><option key={n} value={n}>{Math.round(n*100)}%</option>)}
      </select>
      <button title="下载原图" aria-label="下载原图" disabled={!ready} onClick={()=>void save()}><Download/></button>
      <button title="分享或复制图片" aria-label="分享或复制图片" disabled={!ready} onClick={()=>void save(true)}><Share/><span>分享</span></button>
      <button title="切换沉浸模式" aria-label="切换沉浸模式" onClick={()=>setFocus(!focus)}>{focus?<Minimize2/>:<Maximize2/>}</button>
      <button title="关闭预览" aria-label="关闭预览" disabled={pending} onClick={close}><X/></button>
    </div>
    <div className="rs-body">
      {!focus && !hideRail && items.length>1 && <div className="rs-rail" ref={rail}>{items.map((v,i)=>
        <button key={i} aria-label={"查看图片"+(i+1)} title={v.title} aria-pressed={index===i} onClick={()=>move(i)}><img src={v.src} alt="" loading="lazy"/></button>)}</div>}
      <div className="rs-stage" ref={stage}>
        <div className="rs-image" style={w?{width:w*scale,height:h*scale}:undefined} key={index}>
          <img alt={item.title} src={item.src} ref={photo} draggable={false} onLoad={e=>{
            setDimensions({w:e.currentTarget.naturalWidth,h:e.currentTarget.naturalHeight});
          }} onError={()=>setError("图片加载失败，请更换图片")}/>
          <canvas ref={layer} width={w} height={h} style={{cursor:tool==="pan"?"grab":"crosshair"}}
            onPointerDown={begin} onPointerMove={draw} onPointerUp={finish} onPointerCancel={finish}/>
        </div>
      </div>
    </div>
    {error && !exporting && <p role="status">{error}</p>}
    {!focus && <div className="rs-dock">
      <div className="rs-tools">
        {tools.map(([key,label,Icon])=><button key={key} title={label} aria-label={label} aria-pressed={tool===key} onClick={()=>setTool(key)}>
          <Icon/>{["brush","note","pen"].includes(key) && <span>{label}</span>}</button>)}
        <i/>
        <button title="撤销" aria-label="撤销" disabled={!marks.length} onClick={()=>undo()}><Undo2/></button>
        <button title="重做" aria-label="重做" disabled={!redo.length} onClick={()=>undo(true)}><Redo2/></button>
        <button title="清空选区" aria-label="清空选区" disabled={!marks.length} onClick={()=>update({marks:[],redo:[...marks,...redo]})}><Trash2/></button>
        <i/>
        <button title="移除纯色背景" aria-label="移除背景" disabled={!ready} onClick={()=>exportOptions("matte")}><ScanLine/><span>移除背景</span></button>
        <button title="调整大小" aria-label="调整大小" disabled={!ready} onClick={()=>exportOptions("size")}><Expand/><span>调整大小</span></button>
      </div>
      {(tool!=="pan" || !!marks.length) && <div className="rs-controls">
        {tool!=="pan" && <strong>{tools.find(([k])=>k===tool)?.[1]}</strong>}
        {["brush","eraser","arrow","pen","note"].includes(tool) && <input aria-label="画笔大小" type="range" min={4} max={100} value={size} onChange={e=>setSize(+e.target.value)}/>}
        {(tool==="pen" || tool==="arrow") && <input type="color" value={color} aria-label="标注颜色" onChange={e=>setColor(e.target.value)}/>}
        {!!marks.length && <button title="清除选中物体并补全背景" aria-label="消除选中物体" disabled={!ready || text.startsWith("移除选区内的物体")}
          onClick={()=>update({text:["移除选区内的物体，用周围的材质和纹理自然补全。",text].filter(Boolean).join("\n")})}><WandSparkles/>消除</button>}
        {!!marks.length && <button title="下载标注图" aria-label="下载标注图" disabled={!ready} onClick={()=>void save(false,true)}><Download/>标注图</button>}
      </div>}
      {marks.some(s=>s.kind==="note") && <div className="rs-notes">{marks.map((s,i)=>s.kind==="note" && <label key={i}>
        {i+1}<input autoFocus aria-label={"评论"+(i+1)} placeholder="添加评论" value={s.note || ""} maxLength={300}
          onChange={e=>update({marks:marks.map((m,k)=>k===i?{...m,note:e.target.value}:m)})}/></label>)}</div>}
      <div className="rs-prompt">
        <textarea aria-label="图片修改要求" rows={2} maxLength={3600} value={text} placeholder={marks.length?"描述选区内要修改的细节…":"描述对这张图的修改…"}
          onChange={e=>update({text:e.target.value})} onKeyDown={e=>{if(!e.nativeEvent.isComposing && e.key==="Enter" && !e.shiftKey){e.preventDefault();void send();}}}/>
        <small>{marks.length?"局部修改 · 保留原尺寸":"整图修改 · "+options.size.toUpperCase()} · {options.count} 张</small>
        <button title="提交修改" aria-label="提交修改" disabled={!ready || !request || locked} onClick={()=>void send()}><ArrowUp/></button>
      </div>
    </div>}
    {exporting && <div className="rs-modal"><section role="dialog" aria-label="导出图片">
      <strong>{exporting==="size"?"调整大小":"移除纯色背景"}</strong>
      <canvas ref={exportPreview}/>
      {exporting==="matte" ? <label>容差 <input type="range" min={1} max={100} value={tolerance} onChange={e=>setTolerance(+e.target.value)}/>{tolerance}</label> :
        <label>宽度 <input type="number" value={outputWidth||""} min={1} max={16384} onChange={e=>setOutputWidth(Math.round(+e.target.value))}/> × {outputHeight} px</label>}
      {error && <p role="alert">{error}</p>}
      <div><button onClick={()=>{setExporting(null);setError("");}}>取消</button>
        <button disabled={!ready || !outputWidth} onClick={()=>void save()}><Download/>下载 PNG</button></div>
    </section></div>}
  </dialog>;
}
