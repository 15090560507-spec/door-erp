"use client";

import { useEffect, useEffectEvent, useRef, useState } from "react";
import { MessageCircle, RefreshCw, Trash2, X } from "lucide-react";
import { api, apiErrorMessage } from "@/lib/api";
import type { WeixinSource } from "@/lib/types";
import type { IntakeResult } from "./DoorIntake";

const path = "/door-intake/weixin";
type Inbox = {
  enabled: boolean;
  bound: boolean;
  account: string;
  items: { id: string; updated: number; title: string; dimensions: string; question: string; taskId?: string; syncNote?: string }[];
};
type Draft = IntakeResult & { text: string; turn: number; taskId?: string };

export default function WeixinDrafts({ disabled, ready, empty, onLoad, onTask }: {
  disabled: boolean; ready: boolean; empty: boolean;
  onLoad: (draft: Draft, source: WeixinSource) => void;
  onTask: (id: string) => void;
}) {
  const modal = useRef<HTMLDialogElement>(null);
  const [inbox, setInbox] = useState<Inbox>();
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try { await fn(); }
    catch (e) { setError(apiErrorMessage(e, "微信草稿操作失败，请重试")); }
    finally { setBusy(false); }
  }
  async function refresh() {
    const { data } = await api.get<Inbox>(path + "/drafts");
    setInbox(data);
    if (data.bound) setCode("");
  }
  async function loadDraft(id: string) {
    const { data } = await api.get<Draft>(path + "/drafts/" + id);
    if (modal.current?.open) {
      if (data.taskId) onTask(data.taskId);
      else onLoad(data, { id, turn: data.turn });
      modal.current.close();
    }
  }
  function open(id?: string) {
    modal.current?.showModal();
    setInbox(undefined);
    void run(id && empty ? () => loadDraft(id) : refresh);
  }
  const openFromLink = useEffectEvent(() => {
    const target = new URLSearchParams(window.location.search).get("wx");
    if (!target || (target !== "drafts" && !/^[a-f0-9]{24}$/.test(target))) return;
    window.history.replaceState(window.history.state, "", "/dashboard");
    open(target === "drafts" ? undefined : target);
  });
  useEffect(() => {
    // Let the local draft restore first; never overwrite work already in the form.
    if (!ready || disabled || busy) return;
    const timer = window.setTimeout(() => openFromLink(), 0);
    return () => window.clearTimeout(timer);
  }, [ready, disabled, busy]);
  return <>
    <button type="button" disabled={disabled || busy || !ready} onClick={() => open()}
      className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap text-sm font-medium text-emerald-700 hover:underline">
      <MessageCircle size={16}/>微信草稿
    </button>
    <dialog ref={modal} aria-label="微信草稿" onClose={() => setCode("")}
      className="m-auto max-h-[80dvh] w-[min(30rem,94vw)] rounded-lg bg-white p-4 text-sm font-normal text-zinc-800 shadow-xl backdrop:bg-black/30">
      <header className="flex items-center gap-2 pb-3">
        <strong className="mr-auto text-base">微信草稿</strong>
        <button type="button" disabled={busy} aria-label="刷新草稿" title="刷新草稿" className="p-2"
          onClick={() => void run(refresh)}><RefreshCw size={16} className={busy ? "animate-spin" : ""}/></button>
        <button type="button" aria-label="关闭" title="关闭" className="p-2" onClick={() => modal.current?.close()}><X size={18}/></button>
      </header>
      {error && <p role="alert" className="mb-3 text-red-700">{error}</p>}
      {inbox && <>
        <p className="break-all border-t border-zinc-200 pt-3 text-zinc-600">当前 ERP 账号：<strong className="text-zinc-900">{inbox.account}</strong></p>
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200 py-3">
          {!inbox.enabled ? <span>微信接单未启用</span> : inbox.bound ? <span className="text-emerald-700">微信已绑定</span> :
            code ? <label className="w-full">发给微信 ClawBot（10 分钟内有效）
              <input className="mt-2 w-full rounded border p-2 font-mono" readOnly value={code} onFocus={e => e.target.select()}/>
            </label> : <span>当前账号未绑定微信</span>}
          {inbox.bound ? <button type="button" disabled={busy} className="text-red-700" onClick={() => {
            if (confirm("解除微信绑定？已保存的草稿会保留。")) void run(async () => {
              await api.delete(path + "/binding");
              await refresh();
            });
          }}>解除绑定</button> : inbox.enabled && <button type="button" className="text-blue-700" disabled={busy}
            onClick={() => void run(async () => setCode((await api.post(path + "/code")).data.command))}>
            {code ? "重新生成" : "生成绑定码"}</button>}
        </div>
        {inbox.enabled && (!inbox.bound || !inbox.items.length) && <p className="pt-3 text-xs leading-5 text-zinc-600">
          已在微信接单？给接单助手发“查询绑定”，核对上方账号。草稿只对原账号可见。
        </p>}
        {!!inbox.items.length && !empty && <p className="pt-3 text-amber-800">当前表单已有内容，请在空白新单中载入。</p>}
        {!inbox.items.length && <p className="py-6 text-center text-zinc-500">当前账号近 30 天暂无微信草稿</p>}
        {inbox.items.map(item => <div key={item.id} className="flex items-center gap-2 border-b border-zinc-100 py-3">
          <div className="min-w-0 flex-1 break-all">
            <p className="font-medium">{item.title}</p>
            <p className="mt-1 text-xs text-zinc-500">{new Date(item.updated * 1000).toLocaleString("zh-CN")}{item.dimensions && " · " + item.dimensions}</p>
            {item.taskId && <p className="mt-1 text-xs text-emerald-700">关联任务 · {item.taskId}</p>}
            {item.syncNote && <p className="mt-1 text-xs text-amber-800">{item.syncNote}</p>}
            {(item.question || !item.taskId) && <p className="mt-1 text-xs text-zinc-600">{item.question || "待核对"}</p>}
          </div>
          <button type="button" className="shrink-0 text-blue-700 disabled:text-zinc-400" disabled={busy || !empty}
            onClick={() => void run(() => loadDraft(item.id))}>{item.taskId ? "打开任务" : "载入核对"}</button>
          <button type="button" title="删除草稿" aria-label="删除草稿" disabled={busy} className="p-2 text-zinc-500 hover:text-red-700"
            onClick={() => {
              if (confirm("删除这份微信草稿？不会删除已关联的任务。此操作不可撤销。")) void run(async () => {
                await api.delete(path + "/drafts/" + item.id);
                await refresh();
              });
            }}><Trash2 size={16}/></button>
        </div>)}
      </>}
    </dialog>
  </>;
}
