"use client";

import { useEffect, useRef, useState } from "react";
import { ImagePlus, X } from "lucide-react";
import { Thumbnail } from "./ImageModal";
import type { DoorFormData } from "@/lib/types";

export const parts = { zmks: "正面款式", fmks: "反面款式", zmls: "正面拉手" };
type Part = keyof typeof parts;
export type Photo = { part: Part | "other"; b64: string };
export type ReferenceEditor = {
  photos: Photo[];
  update: (change: (prev: Photo[]) => Photo[]) => void;
};

export function readPhotos(images: string[], data: DoorFormData): Photo[] {
  return images.map((b64, i) => {
    const part = data.ref_image_roles?.[i];
    return { b64, part: part && Object.hasOwn(parts, part) ? part : "other" };
  });
}

export function encodeImage(file: File) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

function useAttach(editor: ReferenceEditor) {
  const [error, setError] = useState("");
  const active = useRef(true);
  useEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  async function attach(part: Part, files: File[]) {
    if (!files.length) return;
    if (files.some(f => !["image/png", "image/jpeg", "image/webp"].includes(f.type) || !f.size || f.size > 8388608)) {
      return setError("请选择 8 MB 以内的 JPG、PNG 或 WebP 图片");
    }
    setError("");
    try {
      const urls = await Promise.all(files.map(encodeImage));
      if (!active.current) return;
      const images = Array.from(new Set(urls.map(url => url.split(",")[1])));
      editor.update(prev => [...prev, ...images
        .filter(b64 => !prev.some(p => p.part === part && p.b64 === b64))
        .map(b64 => ({ part, b64 }))]);
      return images[0];
    } catch {
      setError("图片读取失败，请重试");
    }
  }
  return { attach, error };
}

export function LinkPhoto({ file, editor }: { file: File; editor: ReferenceEditor }) {
  const { attach, error } = useAttach(editor);
  const [linked, setLinked] = useState<{ file: File; b64: string }>();
  const labels = linked?.file === file ? editor.photos
    .filter(p => p.b64 === linked.b64)
    .map(p => p.part === "other" ? "通用" : parts[p.part]) : [];
  return <>
    <select aria-label="关联到表单参考图" title="将这张图片保存到表单" value=""
      className="mt-1 !h-7 !w-24 !px-1 !py-0 !text-xs"
      onChange={async e => {
        const b64 = await attach(e.target.value as Part, [file]);
        if (b64) setLinked({ file, b64 });
      }}>
      <option value="" disabled>存为参考图</option>
      {Object.entries(parts).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
    </select>
    {!!labels.length && <p role="status" className="max-w-28 text-xs text-emerald-700">已关联：{labels.join("、")}</p>}
    {error && <p role="alert" className="text-xs text-red-700">{error}</p>}
  </>;
}

export function PhotoList({ editor, part }: { editor: ReferenceEditor; part?: Photo["part"] }) {
  const photos = editor.photos.filter(p => !part || p.part === part);
  if (!photos.length) return null;
  return <div className="mt-2 flex flex-wrap gap-2">
    {photos.map((photo, index) => {
      const label = (photo.part === "other" ? "通用" : parts[photo.part]) + "参考图 " + (index+1);
      return <div key={index} className="relative">
        <Thumbnail b64={photo.b64} alt={label} width={part ? 62 : 105}/>
        {!part && <p className="text-xs text-zinc-600">{label}</p>}
        <button type="button" aria-label={"删除" + label} title="删除参考图"
          className="absolute -right-1 -top-1 rounded-full bg-zinc-800 p-1 text-white hover:bg-red-600"
          onClick={() => editor.update(prev => prev.filter(p => p !== photo))}><X size={12}/></button>
      </div>;
    })}
  </div>;
}

export function PartField({ editor, part, children }: {
  editor: ReferenceEditor; part: Part; children: React.ReactNode;
}) {
  const picker = useRef<HTMLInputElement>(null);
  const { attach, error } = useAttach(editor);
  const label = "上传" + parts[part] + "参考图";
  return <div className="relative min-w-0"
    onDragOver={e => e.preventDefault()}
    onDrop={e => { e.preventDefault(); void attach(part, Array.from(e.dataTransfer.files)); }}
    onPaste={e => {
      if (!e.clipboardData.files.length) return;
      e.preventDefault();
      if (e.target instanceof HTMLInputElement) e.target.blur();
      void attach(part, Array.from(e.clipboardData.files));
    }}>
    {children}
    <input ref={picker} hidden type="file" multiple aria-label={parts[part] + "图片"} accept="image/jpeg,image/png,image/webp"
      onChange={e => { void attach(part, Array.from(e.target.files ?? [])); e.target.value = ""; }}/>
    <button type="button" aria-label={label} title={label}
      className="absolute -top-1 right-0 rounded p-1 text-blue-600 hover:bg-blue-50"
      onClick={() => picker.current?.click()}><ImagePlus size={17}/></button>
    <PhotoList editor={editor} part={part}/>
    {error && <p role="alert" className="text-xs text-red-700">{error}</p>}
  </div>;
}
