import type { RenderAsset } from "./renderApi";

export const normalizeName = (s: string) => s.normalize("NFKC").toLowerCase().replace(/[\s_-]/g, "");

export function searchAssets(catalog: RenderAsset[], query: string) {
  const keyword = normalizeName(query);
  return catalog.filter(a => [a.name, a.category, ...(a.tags || [])].some(v => normalizeName(v).includes(keyword)));
}

// Longest non-overlapping name wins. Do not silently choose between duplicate names.
export function matchAssets(catalog: RenderAsset[], text: string) {
  const source = normalizeName(text);
  const hits = new Map<string, RenderAsset[]>();
  if (!source) return hits;
  for (const asset of catalog) {
    for (const term of new Set([asset.name, ...(asset.tags || [])].map(normalizeName))) {
      if (term.length < 2 || /^\d+$/.test(term) || !source.includes(term)) continue;
      const list = hits.get(term) ?? [];
      list.push(asset);
      hits.set(term, list);
    }
  }
  const matches = new Map<string, RenderAsset[]>();
  const occupied = new Set<number>();
  for (const term of [...hits.keys()].sort((a,b) => b.length - a.length)) {
    for (let start = source.indexOf(term); start !== -1; start = source.indexOf(term, start + 1)) {
      const end = start + term.length;
      const before = source[start - 1] || "";
      const after = source[end] || "";
      if ((/[a-z0-9]/.test(term[0]) && /[a-z0-9.]/.test(before)) ||
          (/[a-z0-9]$/.test(term) && /[a-z0-9]/.test(after))) continue;
      if (occupied.has(start) || occupied.has(end - 1)) continue;
      for (let i = start; i < end; i++) occupied.add(i);
      if (!/(不要|取消|去掉|不用|移除|不使用)@?$/.test(source.slice(0, start))) {
        matches.set(term, hits.get(term)!);
      }
    }
  }
  return matches;
}
