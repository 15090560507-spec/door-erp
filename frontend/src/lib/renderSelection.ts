export type Point = {x:number; y:number};
export type Stroke = {
  kind:"brush"|"rect"|"oval"|"eraser"|"pen"|"arrow"|"note";
  points:Point[];
  width:number;
  color:string;
  note?:string;
};

export function paint(canvas:HTMLCanvasElement, strokes:Stroke[], mask=false) {
  const ctx=canvas.getContext("2d")!;
  ctx.clearRect(0,0,canvas.width,canvas.height);
  for (const stroke of strokes) {
    const {kind,points,width}=stroke;
    const a=points[0], b=points[points.length-1];
    const dx=b.x-a.x,dy=b.y-a.y;
    ctx.save();
    ctx.fillStyle=ctx.strokeStyle=mask?"white":stroke.color;
    ctx.lineWidth=width;
    ctx.lineCap=ctx.lineJoin="round";
    ctx.beginPath();
    if (kind==="rect" || kind==="oval") {
      if (kind==="rect") ctx.rect(a.x,a.y,dx,dy);
      else ctx.ellipse(a.x+dx/2,a.y+dy/2,Math.abs(dx/2),Math.abs(dy/2),0,0,2*Math.PI);
      ctx.fill();
    } else if (kind==="note" || kind==="arrow") {
      const radius=Math.max(width*2,canvas.width/60);
      if (kind==="arrow" && !mask) {
        const theta=Math.atan2(dy,dx);
        ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);
        for (const angle of [theta-0.5,theta+0.5]) {
          ctx.moveTo(b.x,b.y);ctx.lineTo(b.x-radius*2*Math.cos(angle),b.y-radius*2*Math.sin(angle));
        }
        ctx.stroke();
      } else {
        ctx.arc(b.x,b.y,radius,0,Math.PI*2);ctx.fill();
        if (!mask) {
          ctx.fillStyle="white";ctx.textBaseline="middle";ctx.textAlign="center";
          ctx.font="bold "+radius+"px sans-serif";ctx.fillText(String(strokes.indexOf(stroke)+1),b.x,b.y);
        }
      }
    } else {
      if (kind==="eraser") ctx.globalCompositeOperation="destination-out";
      ctx.moveTo(a.x,a.y);
      if (points.length===1) ctx.lineTo(a.x+.01,a.y);
      else for (const p of points) ctx.lineTo(p.x,p.y);
      ctx.stroke();
    }
    ctx.restore();
  }
  if (mask) {
    ctx.save();ctx.globalCompositeOperation="destination-over";ctx.fillStyle="black";
    ctx.fillRect(0,0,canvas.width,canvas.height);ctx.restore();
  }
}

export function canvasOf(width:number,height:number) {
  if (width<=0 || height<=0 || width*height>20_000_000 || width>16384 || height>16384) throw Error("图片尺寸超出编辑范围");
  const canvas=document.createElement("canvas");
  canvas.width=width;canvas.height=height;
  return canvas;
}

export function asPng(canvas:HTMLCanvasElement) {
  return new Promise<Blob>((resolve,reject)=>canvas.toBlob(b=>b?resolve(b):reject(Error("图片导出失败")),"image/png"));
}

// Remove only matte connected to an outer edge. Interior highlights on metal
// and white details behind a closed outline must remain opaque.
export function clearMatte(canvas:HTMLCanvasElement,tolerance:number) {
  const ctx=canvas.getContext("2d")!;
  const {width:w,height:h}=canvas;
  const pixels=ctx.getImageData(0,0,w,h);
  const {data}=pixels;
  const samples=[0,w-1,w*(h-1),w*h-1].map(i=>data.slice(i*4,i*4+3));
  const distance=(a:Uint8ClampedArray,b:Uint8ClampedArray)=>Math.max(...a.map((c,i)=>Math.abs(c-b[i])));
  const score=(a:Uint8ClampedArray)=>samples.reduce((sum,b)=>sum+distance(a,b),0);
  const [r,g,b]=samples.sort((a,b)=>score(a)-score(b))[0];
  const queue=new Uint32Array(w*h);
  let next=0,end=0;
  function add(i:number) {
    const p=i*4;
    if (!data[p+3] || Math.abs(data[p]-r)>tolerance || Math.abs(data[p+1]-g)>tolerance || Math.abs(data[p+2]-b)>tolerance) return;
    data[p+3]=0;queue[end++]=i;
  }
  for(let x=0;x<w;x++){add(x);add((h-1)*w+x);}
  for(let y=0;y<h;y++){add(y*w);add(y*w+w-1);}
  while(next<end) {
    const i=queue[next++];
    if (i%w) add(i-1);
    if (i%w!==w-1) add(i+1);
    if (i>=w) add(i-w);
    if (i<w*(h-1)) add(i+w);
  }
  if (!end || end===w*h) throw Error("未识别到独立的纯色背景，请调整容差");
  ctx.putImageData(pixels,0,0);
}
