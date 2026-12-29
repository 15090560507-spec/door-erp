"use client";

import { useEffect, useState } from "react";
import { ArrowLeft, Download, FileSliders, LoaderCircle, RefreshCw } from "lucide-react";
import Link from "next/link";
import { api, downloadFileFromUrl } from "@/lib/api";

type Details = { customer: string; door: string; size: string; changes: string[] };

function message(error: unknown) {
  const status = (error as { response?: { status?: number } })?.response?.status;
  if (status === 403) return "当前账号没有查看图纸的权限。";
  if (status === 404 || status === 409) return "图纸已变更、链接已失效或登录账号不匹配。请用绑定的账号从微信重新获取。";
  return "暂时无法获取图纸，请稍后重试。";
}

export default function WeixinCadFile({ id }: { id: string }) {
  const path = "/door-intake/weixin/cad/" + id;
  const [details, setDetails] = useState<Details>();
  const [image, setImage] = useState("");
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [downloading, setDownloading] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let url = "";
    async function load() {
      try {
        const res = await api.get<Details>(path + "/details", { signal });
        if (signal.aborted) return;
        setDetails(res.data);
        const preview = await api.get<Blob>(path + "/preview", { signal, responseType: "blob", timeout: 180000 });
        if (signal.aborted) return;
        url = URL.createObjectURL(preview.data);
        setImage(url);
      } catch (e) {
        if (!signal.aborted) setError(message(e));
      }
    }
    void load();
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [path, revision]);

  async function download() {
    if (!details || downloading) return;
    setDownloading(true);
    try {
      const name = (details.customer + "-" + details.size).replace(/[\\/:*?"<>|]/g, "_");
      await downloadFileFromUrl(path + "/dxf", name + ".dxf");
    } catch (e) {
      setError(message(e));
    } finally {
      setDownloading(false);
    }
  }

  return (
    <main className="min-h-screen bg-zinc-100 text-zinc-900">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-200 bg-white px-5 py-4">
        <Link href="/dashboard" className="flex items-center gap-2 text-sm text-zinc-600 hover:text-blue-700">
          <ArrowLeft size={18} />任务总览
        </Link>
        <span className="flex items-center gap-2 text-sm font-semibold"><FileSliders size={18} />CAD 图纸</span>
      </header>
      <div className="mx-auto flex max-w-[1600px] flex-col gap-5 p-4 md:flex-row-reverse md:p-7">
        {details && (
          <aside className="min-w-0 break-words md:w-72 md:shrink-0">
            <h1 className="text-xl font-semibold">{details.customer}</h1>
            <p className="mt-1 text-sm text-zinc-600">{details.door} · {details.size}</p>
            {details.changes.length > 0 && (
              <div className="mt-4 border-t border-zinc-300 pt-3 text-sm">
                <h2 className="mb-2 font-medium text-blue-700">临时调整 · 原单未改</h2>
                <ul className="space-y-1">{details.changes.map(change => <li key={change}>{change}</li>)}</ul>
              </div>
            )}
            <button disabled={downloading} onClick={download}
              className="mt-5 flex min-h-11 w-full items-center justify-center gap-2 rounded-lg bg-blue-600 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-60">
              {downloading ? <LoaderCircle className="animate-spin" size={18} /> : <Download size={18} />}
              {downloading ? "正在生成 DXF" : "下载 DXF"}
            </button>
          </aside>
        )}
        <section aria-live="polite" className="min-w-0 flex-1">
          {error ? (
            <div className="flex flex-col items-center gap-4 py-12 text-center text-sm">
              <p>{error}</p>
              <button className="flex items-center gap-2 text-blue-700" onClick={() => {
                setError(""); setImage(""); setDetails(undefined); setRevision(n => n + 1);
              }}><RefreshCw size={16} />重新加载</button>
            </div>
          ) : image ? (
            // The authenticated object URL is local to this page.
            // eslint-disable-next-line @next/next/no-img-element
            <img src={image} alt="订货单 CAD 线稿" className="w-full bg-white shadow-sm" />
          ) : (
            <p className="flex items-center justify-center gap-2 py-16 text-sm text-zinc-600">
              <LoaderCircle size={18} className="animate-spin" />正在生成预览
            </p>
          )}
        </section>
      </div>
    </main>
  );
}
