import { useCallback, useEffect, useRef, useState } from "react";

type Draft = { snapshot: string; base: string | null; time: number };
let connection: Promise<IDBDatabase> | undefined;

// 参考图可能超过 localStorage 容量，整份草稿使用一个 IndexedDB 事务。
function database() {
  if (!connection) {
    connection = new Promise<IDBDatabase>((resolve, reject) => {
      const req = indexedDB.open("door-edit-drafts", 1);
      req.onupgradeneeded = () => req.result.createObjectStore("drafts");
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }
  return connection;
}

async function draftRecord(key: string, value?: Draft | null) {
  const db = await database();
  return new Promise<Draft | undefined>((resolve, reject) => {
    const tx = db.transaction("drafts", value === undefined ? "readonly" : "readwrite");
    const store = tx.objectStore("drafts");
    const read = value === undefined ? store.get(key) : null;
    if (value === null) store.delete(key);
    else if (value) store.put(value, key);
    tx.oncomplete = () => resolve(read?.result);
    tx.onabort = () => reject(tx.error);
  });
}

export function useDrawingDraft(key: string | null, snapshot: string, base: string | null, dirty: boolean,
  restore: (snapshot: string) => void) {
  const [ready, setReady] = useState<string | null>(null);
  const [status, setStatus] = useState("");
  const [writtenSnapshot, setWrittenSnapshot] = useState<string | null>(null);
  const pending = useRef<number | null>(null);
  const lastWrite = useRef<string | null>(null);
  const latest = useRef({ snapshot, base, restore });
  useEffect(() => { latest.current = { snapshot, base, restore }; }, [snapshot, base, restore]);

  const clear = useCallback(() => {
    if (pending.current !== null) window.clearTimeout(pending.current);
    pending.current = null;
    lastWrite.current = null;
    setStatus("");
    setWrittenSnapshot(null);
    if (key) void draftRecord(key, null).catch(() => setStatus("本机草稿清理失败"));
  }, [key]);

  useEffect(() => {
    let active = true;
    if (!key) return;
    void draftRecord(key).then(draft => {
      if (!active || !draft || draft.snapshot === latest.current.snapshot) return;
      const changed = draft.base !== latest.current.base;
      const time = new Date(draft.time).toLocaleString("zh-CN");
      const warning = changed ? "服务器图纸与草稿来源不一致，请先核对。恢复只替换当前页面内容，不会自动提交。" : "";
      if (window.confirm("发现 " + time + " 的本机草稿。是否恢复？" + warning)) {
        latest.current.restore(draft.snapshot);
      } else if (window.confirm("确定删除这份本机草稿吗？取消则暂时保留。")) clear();
    }).catch(() => { if (active) setStatus("本机草稿不可用，请手动保存"); })
      .finally(() => { if (active) setReady(key); });
    return () => { active = false; setReady(null); setStatus(""); setWrittenSnapshot(null); };
  }, [key, clear]);

  useEffect(() => {
    if (!key || ready !== key) return;
    if (!dirty) {
      if (lastWrite.current === key) clear();
      return;
    }
    let active = true;
    const save = () => {
      if (pending.current === null) return;
      window.clearTimeout(pending.current);
      pending.current = null;
      lastWrite.current = key;
      void draftRecord(key, { snapshot, base, time: Date.now() }).then(() => {
        if (active) {
          setWrittenSnapshot(snapshot);
          setStatus("本机草稿已保存");
        }
      }).catch(() => { if (active) setStatus("草稿写入失败，请手动保存"); });
    };
    pending.current = window.setTimeout(save, 800);
    window.addEventListener("pagehide", save);
    return () => {
      active = false;
      window.removeEventListener("pagehide", save);
      if (pending.current !== null) window.clearTimeout(pending.current);
      pending.current = null;
    };
  }, [key, ready, dirty, snapshot, base, clear]);
  const writing = dirty && writtenSnapshot !== snapshot && (!status || status === "本机草稿已保存");
  return { ready: !!key && ready === key, status: writing ? "正在保存本机草稿…" : status, clear };
}
