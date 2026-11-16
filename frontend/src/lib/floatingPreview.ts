export type FloatingPosition = { x: number; y: number };
export type FloatingSize = { width: number; height: number };
export type ResizeCorner = "nw" | "ne" | "sw" | "se";
type Size = FloatingSize;
export const DEFAULT_FLOATING_SIZE: FloatingSize = { width: 510, height: 660 };

export function clampFloatingSize(size: FloatingSize, viewport: Size): FloatingSize {
  const widthLimit = Math.max(1, viewport.width - 16), heightLimit = Math.max(1, viewport.height - 16);
  return {
    width: Math.max(Math.min(280, widthLimit), Math.min(size.width, widthLimit)),
    height: Math.max(Math.min(240, heightLimit), Math.min(size.height, heightLimit)),
  };
}

export function shouldDockPreview(canvasTop: number, canvasHeight: number, viewportHeight: number): boolean {
  return canvasHeight > 0 && canvasTop + canvasHeight / 2 <= viewportHeight;
}

export function clampFloatingPosition(position: FloatingPosition, panel: Size, viewport: Size): FloatingPosition {
  const margin = 8;
  return {
    x: Math.max(margin, Math.min(position.x, Math.max(margin, viewport.width - panel.width - margin))),
    y: Math.max(margin, Math.min(position.y, Math.max(margin, viewport.height - panel.height - margin))),
  };
}

export function initialFloatingPosition(viewport: Size): FloatingPosition {
  const panel = clampFloatingSize(DEFAULT_FLOATING_SIZE, viewport);
  return clampFloatingPosition({ x: viewport.width - panel.width - 16, y: 96 }, panel, viewport);
}

export function rightAnchoredPosition(y: number, size: Size, viewport: Size): FloatingPosition {
  return clampFloatingPosition({ x: viewport.width - size.width - 16, y }, size, viewport);
}

export function resizeFloatingCorner(position: FloatingPosition, size: Size, corner: ResizeCorner, dx: number, dy: number, viewport: Size) {
  const west = corner.includes("w"), north = corner.includes("n");
  const anchorX = west ? position.x + size.width : position.x;
  const anchorY = north ? position.y + size.height : position.y;
  const limits = { width: (west ? anchorX - 8 : viewport.width - anchorX - 8) + 16,
    height: (north ? anchorY - 8 : viewport.height - anchorY - 8) + 16 };
  const next = clampFloatingSize({ width: size.width + (west ? -dx : dx), height: size.height + (north ? -dy : dy) }, limits);
  return { size: next, position: { x: west ? anchorX - next.width : anchorX, y: north ? anchorY - next.height : anchorY } };
}
