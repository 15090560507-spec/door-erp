"use client";

import { useEffect, useMemo, useRef, useState, type ReactNode, type PointerEvent, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { ChevronDown, ChevronUp, GripHorizontal, Maximize2, Minus, Plus, RefreshCw } from "lucide-react";
import type { DoorFormData } from "@/lib/types";
import { apiErrorMessage, generateCadPreview } from "@/lib/api";
import { LatestPreviewQueue, previewFingerprint, previewReadiness } from "@/lib/liveCadPreview";
import CadPreviewPanel, { type CadPreviewSide } from "./CadPreviewPanel";
import { clampFloatingPosition, clampFloatingSize, DEFAULT_FLOATING_SIZE, initialFloatingPosition, rightAnchoredPosition, resizeFloatingCorner, shouldDockPreview, type FloatingPosition, type FloatingSize, type ResizeCorner } from "@/lib/floatingPreview";

type Props = {
  data: DoorFormData; children: ReactNode; actions: ReactNode;
  svg: string | null; renderedKey: string; manualLoading: boolean;
  onPreview: (svg: string, fingerprint: string) => void;
};
type Motion = { pointerId: number; clientX: number; clientY: number; origin: FloatingPosition; size: FloatingSize; corner?: ResizeCorner };

const sizeKey = "door-preview-size-v1";
function rememberSize(size: FloatingSize) {
  try { localStorage.setItem(sizeKey, JSON.stringify(size)); } catch { /* 禁用存储仍可调整 */ }
}

function preferredSize() {
  try {
    const value = JSON.parse(localStorage.getItem(sizeKey) || "null");
    if (Number.isFinite(value?.width) && Number.isFinite(value?.height)) return value as FloatingSize;
  } catch { /* 使用自适应尺寸 */ }
  return null;
}

function fittedSize(right: number, preferred: FloatingSize | null) {
  const space = window.innerWidth - right - 28;
  const width = space >= 340 ? Math.min(space, DEFAULT_FLOATING_SIZE.width)
    : Math.min(DEFAULT_FLOATING_SIZE.width, Math.max(320, window.innerWidth * 0.25));
  return clampFloatingSize(preferred ?? { width, height: Math.min(660, width * 1.45) },
    { width: innerWidth, height: innerHeight });
}

export default function DrawingFormWorkspace({ data, children, actions, svg, renderedKey, manualLoading, onPreview }: Props) {
  const [automatic, setAutomatic] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [collapsed, setCollapsed] = useState(false);
  const [position, setPosition] = useState<FloatingPosition | null>(null);
  const [size, setSize] = useState(DEFAULT_FLOATING_SIZE);
  const [docked, setDocked] = useState(false);
  const [home, setHome] = useState<HTMLDivElement | null>(null);
  const [side, setSide] = useState<CadPreviewSide>("front");
  const panelRef = useRef<HTMLElement>(null);
  const dockRegionRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<Motion | null>(null);
  const moveFrame = useRef<number | null>(null);
  const pending = useRef<{ position: FloatingPosition; size?: FloatingSize } | null>(null);
  const sizeRef = useRef(size);
  const rightAnchored = useRef(true);
  const workspace = useRef<HTMLDivElement>(null);
  const preferred = useRef<FloatingSize | null>(null);
  const manualCollapse = useRef(false);
  const queue = useRef<LatestPreviewQueue<DoorFormData> | null>(null);
  const latest = useRef(data);
  const key = useMemo(() => previewFingerprint(data), [data]);
  const readiness = previewReadiness(data);
  const minimized = collapsed && !docked;
  const generating = busy || manualLoading;

  useEffect(() => {
    const worker = new LatestPreviewQueue(generateCadPreview, {
      success: (value, fingerprint) => { onPreview(value, fingerprint); setError(""); },
      error: value => setError(apiErrorMessage(value, "预览更新失败，请重试")),
      busy: setBusy,
    });
    queue.current = worker;
    return () => { worker.dispose(); queue.current = null; };
  }, [onPreview]);
  useEffect(() => { latest.current = data; }, [data]);
  useEffect(() => { sizeRef.current = size; }, [size]);
  useEffect(() => {
    const worker = queue.current;
    if (!worker) return;
    worker.setDesired(key);
    worker.cancelPending();
    if (!automatic || readiness || minimized) return;
    const timer = window.setTimeout(() => worker.enqueue(key, latest.current), 1500);
    return () => window.clearTimeout(timer);
  }, [key, automatic, readiness, minimized]);
  useEffect(() => {
    if (!manualLoading) return;
    manualCollapse.current = true;
    // 即使接口在下一帧之前返回，也应显示手动预览。
    requestAnimationFrame(() => setCollapsed(false));
  }, [manualLoading]);
  useEffect(() => {
    preferred.current = preferredSize();
    const resize = () => {
      const viewport = { width: innerWidth, height: innerHeight };
      const right = workspace.current?.getBoundingClientRect().right ?? innerWidth;
      const next = fittedSize(right, preferred.current);
      if (!manualCollapse.current) setCollapsed(innerWidth - right < next.width + 28 || innerHeight < 620);
      setSize(next);
      const bounds = panelRef.current?.dataset.minimized === "true"
        ? panelRef.current.getBoundingClientRect() : next;
      setPosition(value => rightAnchored.current ? rightAnchoredPosition(value?.y ?? 96, bounds, viewport)
        : clampFloatingPosition(value ?? initialFloatingPosition(viewport), next, viewport));
    };
    const frame = requestAnimationFrame(resize);
    const observer = new ResizeObserver(resize);
    if (workspace.current) observer.observe(workspace.current);
    window.addEventListener("resize", resize);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      window.removeEventListener("resize", resize);
      if (moveFrame.current !== null) cancelAnimationFrame(moveFrame.current);
    };
  }, []);
  useEffect(() => {
    let frame: number | null = null;
    const measure = () => {
      frame = null;
      const rect = dockRegionRef.current?.getBoundingClientRect();
      if (rect) setDocked(shouldDockPreview(rect.top, rect.height, innerHeight));
    };
    const schedule = () => { if (frame === null) frame = requestAnimationFrame(measure); };
    const observer = new ResizeObserver(schedule);
    if (dockRegionRef.current) {
      observer.observe(dockRegionRef.current);
      const workspace = dockRegionRef.current.parentElement?.parentElement;
      if (workspace) observer.observe(workspace);
    }
    window.addEventListener("scroll", schedule, true);
    window.addEventListener("resize", schedule);
    schedule();
    return () => {
      observer.disconnect();
      window.removeEventListener("scroll", schedule, true);
      window.removeEventListener("resize", schedule);
      if (frame !== null) cancelAnimationFrame(frame);
    };
  }, []);
  const positioned = position !== null;
  useEffect(() => {
    if (!positioned || docked || !panelRef.current) return;
    const observer = new ResizeObserver(() => {
      if (panelRef.current?.dataset.previewMode !== "floating") return;
      const rect = panelRef.current?.getBoundingClientRect();
      if (!rect) return;
      setPosition(value => {
        if (!value) return value;
        const viewport = { width: innerWidth, height: innerHeight };
        const next = rightAnchored.current ? rightAnchoredPosition(value.y, rect, viewport) : clampFloatingPosition(value, rect, viewport);
        return next.x === value.x && next.y === value.y ? value : next;
      });
    });
    observer.observe(panelRef.current);
    return () => observer.disconnect();
  }, [positioned, docked]);
  const endMotion = () => {
    if (dragRef.current?.corner) {
      preferred.current = pending.current?.size ?? sizeRef.current;
      rememberSize(preferred.current);
    }
    dragRef.current = null;
    if (moveFrame.current !== null) { cancelAnimationFrame(moveFrame.current); moveFrame.current = null; }
    if (pending.current) {
      setPosition(pending.current.position);
      if (pending.current.size) setSize(pending.current.size);
    }
    pending.current = null;
  };
  const startMotion = (event: PointerEvent<HTMLElement>, corner?: ResizeCorner) => {
    if (!event.isPrimary || event.button !== 0 || !position || docked) return;
    event.preventDefault();
    event.stopPropagation();
    dragRef.current = { pointerId: event.pointerId, clientX: event.clientX, clientY: event.clientY, origin: position, size, corner };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const moveMotion = (event: PointerEvent<HTMLElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    const dx = event.clientX - drag.clientX, dy = event.clientY - drag.clientY;
    const viewport = { width: innerWidth, height: innerHeight };
    if (dx === 0 && dy === 0) return;
    rightAnchored.current = false;
    manualCollapse.current = true;
    pending.current = drag.corner ? resizeFloatingCorner(drag.origin, drag.size, drag.corner, dx, dy, viewport) : {
      position: clampFloatingPosition({ x: drag.origin.x + dx, y: drag.origin.y + dy }, panelRef.current?.getBoundingClientRect() ?? drag.size, viewport),
    };
    if (moveFrame.current === null) moveFrame.current = requestAnimationFrame(() => {
      moveFrame.current = null;
      if (pending.current) {
        setPosition(pending.current.position);
        if (pending.current.size) setSize(pending.current.size);
      }
      pending.current = null;
    });
  };
  const startResize = (event: PointerEvent<HTMLButtonElement>) => startMotion(event, event.currentTarget.dataset.previewResize as ResizeCorner);
  const moveWithKeys = (event: KeyboardEvent<HTMLDivElement>) => {
    const direction = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
    if (!direction || !position || docked) return;
    event.preventDefault();
    const step = event.shiftKey ? 50 : 10;
    rightAnchored.current = false;
    manualCollapse.current = true;
    setPosition(clampFloatingPosition({ x: position.x + direction[0] * step, y: position.y + direction[1] * step },
      panelRef.current?.getBoundingClientRect() ?? size, { width: innerWidth, height: innerHeight }));
  };
  const scaleWindow = (factor: number) => {
    const viewport = { width: innerWidth, height: innerHeight };
    const next = clampFloatingSize({ width: size.width * factor, height: size.height * factor }, viewport);
    preferred.current = next;
    rememberSize(next);
    setSize(next);
    setPosition(value => value && (rightAnchored.current ? rightAnchoredPosition(value.y, next, viewport) : clampFloatingPosition(value, next, viewport)));
  };
  const resetWindow = () => {
    rightAnchored.current = true;
    preferred.current = null;
    try { localStorage.removeItem(sizeKey); } catch { /* 临时重置 */ }
    const next = fittedSize(workspace.current?.getBoundingClientRect().right ?? innerWidth, null);
    setSize(next);
    setPosition(rightAnchoredPosition(96, next, { width: innerWidth, height: innerHeight }));
  };
  const refresh = () => {
    if (readiness) return;
    queue.current?.setDesired(key);
    queue.current?.enqueue(key, data);
  };
  const target = docked ? home : typeof document === "undefined" ? null : document.body;
  const floatingStyle = position ? {
    left: position.x,
    top: position.y, width: minimized ? Math.min(size.width, 284) : size.width,
    height: minimized ? undefined : size.height,
  } : undefined;
  return (
    <div ref={workspace} className="drawing-form-workspace">
      <div className="drawing-form-editor">
        <div className="min-w-0">{children}</div>
        <div data-preview-action-boundary className="mt-4">{actions}</div>
      </div>
      <div ref={setHome} data-preview-home className="drawing-preview-home mt-4">
        <div ref={dockRegionRef} data-preview-dock-region className="drawing-preview-dock-region" />
        {!docked && <div aria-hidden="true" className="drawing-preview-home-placeholder"><h4 className="text-base font-semibold">CAD 图纸预览</h4></div>}
      </div>
      {position && target && createPortal(
        <aside ref={panelRef} data-live-cad-preview data-preview-mode={docked ? "docked" : "floating"} data-minimized={minimized}
          aria-label={docked ? "CAD 图纸预览" : "图纸悬浮预览"}
          className={docked ? "drawing-preview-home-panel" : "drawing-preview-dock"} style={docked ? undefined : floatingStyle}>
          <div className="flex shrink-0 items-center justify-between gap-2">
            {docked ? <h4 className="text-base font-semibold text-[#242429]">CAD 图纸预览</h4> :
              <div role="button" tabIndex={0} aria-label="移动图纸小窗" onDoubleClick={resetWindow} title="拖动小窗，双击恢复默认位置和大小" data-preview-drag-handle
                onPointerDown={event => startMotion(event)} onPointerMove={moveMotion} onPointerUp={endMotion} onPointerCancel={endMotion} onLostPointerCapture={endMotion}
                onKeyDown={moveWithKeys} className="flex min-h-9 min-w-0 flex-1 cursor-grab touch-none select-none items-center gap-2 text-[#636366] active:cursor-grabbing">
                <GripHorizontal size={16} aria-hidden="true" /><h4 className="whitespace-nowrap text-sm font-semibold text-[#242429]">图纸小窗</h4>
              </div>}
            <label className="flex cursor-pointer items-center gap-2 text-xs text-[#62626B]">
              自动预览<input type="checkbox" role="switch" aria-label="自动预览" checked={automatic}
                onChange={event => setAutomatic(event.target.checked)} className="h-4 w-4 accent-[#007AFF]" />
            </label>
            {!docked && <button type="button" onClick={() => { manualCollapse.current = true; setCollapsed(value => !value); }} aria-label={collapsed ? "展开小窗" : "收起小窗"}
              title={collapsed ? "展开小窗" : "收起小窗"} aria-expanded={!collapsed}
              className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md text-[#636366] hover:bg-[#F2F2F7]">
              {collapsed ? <><ChevronDown size={16} className="max-[701px]:hidden" /><Maximize2 size={18} className="min-[701px]:hidden" /></> : <ChevronUp size={16} />}
            </button>}
          </div>
          {!minimized && <div className="drawing-preview-body">
            <div className="my-3 flex items-center justify-between gap-2">
              <span role="status" className="text-xs text-[#777780]">{generating ? "正在更新..." : readiness || (svg && renderedKey !== key ? "参数已修改，待刷新" : automatic ? "自动预览已开启" : "自动预览已关闭")}</span>
              <div className="flex shrink-0 items-center gap-1">
                {!docked && <>
                  <button type="button" onClick={() => scaleWindow(1 / 1.1)} aria-label="缩小小窗" title="缩小小窗" className="ui-button ui-button--secondary !h-8 !w-8 !p-0"><Minus size={15} /></button>
                  <button type="button" onClick={() => scaleWindow(1.1)} aria-label="放大小窗" title="放大小窗" className="ui-button ui-button--secondary !h-8 !w-8 !p-0"><Plus size={15} /></button>
                </>}
                <button type="button" onClick={refresh} disabled={generating || Boolean(readiness)} title="刷新小窗" aria-label="刷新小窗"
                  className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-[#D1D5DB] text-[#636366] hover:text-[#007AFF] disabled:opacity-40"><RefreshCw size={15} className={generating ? "animate-spin" : ""} /></button>
              </div>
            </div>
            {error && <p role="alert" className="mb-3 text-xs text-[#C93531]">{error}</p>}
            {svg ? <CadPreviewPanel svg={svg} loading={false} embedded side={side} onSideChange={setSide} />
              : <div className={docked ? "drawing-preview-empty drawing-preview-empty--large" : "drawing-preview-empty"}>{generating ? "正在生成预览..." : "暂无预览"}</div>}
          </div>}
          {!docked && !minimized && (["nw", "ne", "sw", "se"] as const).map(corner => <button key={corner} type="button"
            data-preview-resize={corner} aria-label={`调整小窗大小-${corner}`} title="拖动调整小窗大小"
            onPointerDown={startResize} onPointerMove={moveMotion} onPointerUp={endMotion} onPointerCancel={endMotion} onLostPointerCapture={endMotion}
            onKeyDown={event => { if (event.key === "ArrowUp" || event.key === "ArrowRight") { event.preventDefault(); scaleWindow(1.1); }
              if (event.key === "ArrowDown" || event.key === "ArrowLeft") { event.preventDefault(); scaleWindow(1 / 1.1); } }}
            style={{ [corner.includes("n") ? "top" : "bottom"]: 0, [corner.includes("w") ? "left" : "right"]: 0,
              cursor: corner === "nw" || corner === "se" ? "nwse-resize" : "nesw-resize" }}
            className="absolute z-10 flex h-6 w-6 touch-none items-center justify-center rounded text-[#777780] hover:bg-[#E7F1FF] hover:text-[#007AFF] focus-visible:outline-2">
            <Maximize2 size={14} aria-hidden="true" className={corner === "nw" || corner === "se" ? "rotate-90" : ""} />
          </button>)}
        </aside>, target)}
    </div>
  );
}
