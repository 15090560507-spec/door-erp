"use client";

import { useState, useEffect, useRef, useId } from "react";
import type { DragEvent } from "react";
import { ArrowDown, ArrowUp, GripVertical, Trash2 } from "lucide-react";
import type { QuoteItem } from "@/lib/quoteTypes";
import {
  createEmptyQuoteItem,
  normalizeOpenDirection,
  quoteItemAmountText,
  quoteItemQuantityText,
  UNIT_OPTIONS,
} from "@/lib/quoteTypes";
import { getAccessories } from "@/lib/quoteApi";
import type { Accessory } from "@/lib/quoteTypes";

interface Props {
  items: QuoteItem[];
  onChange: (items: QuoteItem[]) => void;
}

export default function QuoteItemsTable({ items, onChange }: Props) {
  const [suggestions, setSuggestions] = useState<{ rowId: string; matches: Accessory[] } | null>(null);
  const [draggedRowId, setDraggedRowId] = useState<string | null>(null);
  const [dropTargetRowId, setDropTargetRowId] = useState<string | null>(null);
  const searchTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const searchGeneration = useRef(0);
  const containerRef = useRef<HTMLDivElement>(null);
  const unitOptionsId = useId();
  const totalAmount = items.reduce((sum, item) => {
    const amount = Number(quoteItemAmountText(item));
    return sum + (Number.isFinite(amount) ? amount : 0);
  }, 0);

  // Close suggestions on outside click
  useEffect(() => {
    function handleClick(e: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        if (searchTimer.current) clearTimeout(searchTimer.current);
        searchTimer.current = null;
        searchGeneration.current += 1;
        setSuggestions(null);
      }
    }
    document.addEventListener("mousedown", handleClick);
    return () => {
      document.removeEventListener("mousedown", handleClick);
      if (searchTimer.current) clearTimeout(searchTimer.current);
      searchTimer.current = null;
      searchGeneration.current += 1;
    };
  }, []);

  function invalidateAccessorySearch() {
    if (searchTimer.current) clearTimeout(searchTimer.current);
    searchTimer.current = null;
    searchGeneration.current += 1;
    setSuggestions(null);
  }

  function updateItem(rowId: string | undefined, field: keyof QuoteItem, value: string | number | null) {
    if (!rowId) return;
    const next = items.map((item) => {
      if (item.rowId !== rowId) return item;
      if (field === "productName" && !String(value || "").trim()) {
        return { ...createEmptyQuoteItem(), rowId: item.rowId };
      }
      const updated = { ...item, [field]: value };
      // Clear accessoryId when productName is manually changed
      if (field === "productName") updated.accessoryId = null;
      if (field === "productName" && item.pricingRole === "frameTrim") updated.pricingRole = "";
      return updated;
    });
    onChange(next);
  }

  function handleProductSearch(rowId: string | undefined, query: string) {
    if (!rowId) return;
    updateItem(rowId, "productName", query);
    if (searchTimer.current) clearTimeout(searchTimer.current);
    searchTimer.current = null;
    const generation = ++searchGeneration.current;
    setSuggestions(null);
    if (!query.trim()) {
      return;
    }
    searchTimer.current = setTimeout(async () => {
      searchTimer.current = null;
      try {
        const matches = await getAccessories(query);
        if (searchGeneration.current !== generation) return;
        if (matches.length) {
          setSuggestions({ rowId, matches });
        } else {
          setSuggestions(null);
        }
      } catch {
        if (searchGeneration.current === generation) setSuggestions(null);
      }
    }, 200);
  }

  function selectAccessory(rowId: string | undefined, acc: Accessory) {
    if (!rowId) return;
    invalidateAccessorySearch();
    const next = items.map((item) => {
      if (item.rowId !== rowId) return item;
      return {
        ...item,
        accessoryId: acc.id,
        pricingRole: "" as const,
        category: acc.category || "",
        productName: acc.name,
        unit: acc.unit || "m2",
        unitPrice: acc.unitPrice ?? 0,
      };
    });
    onChange(next);
  }

  function addRow() {
    onChange([...items, createEmptyQuoteItem()]);
  }

  function removeRow(rowId: string | undefined) {
    if (!rowId || items.length <= 1) return;
    invalidateAccessorySearch();
    onChange(items.filter((item) => item.rowId !== rowId));
  }

  function moveRow(from: number, to: number) {
    if (from === to || from < 0 || to < 0 || from >= items.length || to >= items.length) return;
    const next = [...items];
    const [moved] = next.splice(from, 1);
    next.splice(to, 0, moved);
    invalidateAccessorySearch();
    onChange(next);
  }

  function handleDragStart(event: DragEvent<HTMLSpanElement>, rowId: string | undefined) {
    if (!rowId) {
      event.preventDefault();
      return;
    }
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", rowId);
    setDraggedRowId(rowId);
    setDropTargetRowId(null);
  }

  function handleDragOver(event: DragEvent<HTMLTableRowElement>, rowId: string | undefined) {
    if (!draggedRowId || !rowId || draggedRowId === rowId) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    setDropTargetRowId(rowId);
  }

  function handleDrop(event: DragEvent<HTMLTableRowElement>, rowId: string | undefined) {
    event.preventDefault();
    if (!draggedRowId || !rowId) return;
    const from = items.findIndex((item) => item.rowId === draggedRowId);
    const to = items.findIndex((item) => item.rowId === rowId);
    moveRow(from, to);
    setDraggedRowId(null);
    setDropTargetRowId(null);
  }

  function handleDragEnd() {
    setDraggedRowId(null);
    setDropTargetRowId(null);
  }

  return (
    <div ref={containerRef} className="w-full min-w-0 overflow-x-auto pb-1">
      <table className="w-full min-w-[920px] table-fixed text-[12px] xl:text-[13px]">
        <colgroup>
          <col className="w-[25%]" />
          <col className="w-[7%]" />
          <col className="w-[7%]" />
          <col className="w-[11%]" />
          <col className="w-[7%]" />
          <col className="w-[9%]" />
          <col className="w-[9%]" />
          <col className="w-[12%]" />
          <col className="w-[13%]" />
        </colgroup>
        <thead>
          <tr className="border-b border-[#E5E5EA]/60">
            <th className="px-2 py-2 text-left font-medium text-[#8E8E93]">品名型号</th>
            <th className="px-1 py-2 text-left font-medium text-[#8E8E93]">宽</th>
            <th className="px-1 py-2 text-left font-medium text-[#8E8E93]">高</th>
            <th className="px-1 py-2 text-left font-medium text-[#8E8E93]">开启方向</th>
            <th className="px-1 py-2 text-left font-medium text-[#8E8E93]">单位</th>
            <th className="px-1 py-2 text-left font-medium text-[#8E8E93]">单樘用量</th>
            <th className="px-1 py-2 text-left font-medium text-[#8E8E93]">单价</th>
            <th className="px-1 py-2 text-left font-medium text-[#8E8E93]">单樘金额</th>
            <th className="px-1 py-2 text-center font-medium text-[#8E8E93]">操作</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item, index) => (
            <tr
              key={item.rowId}
              onDragOver={(event) => handleDragOver(event, item.rowId)}
              onDrop={(event) => handleDrop(event, item.rowId)}
              className={`border-b border-[#E5E5EA]/30 transition-colors ${
                draggedRowId === item.rowId
                  ? "bg-[#F2F2F7] opacity-50"
                  : dropTargetRowId === item.rowId
                    ? "bg-[#007AFF]/10"
                    : "hover:bg-[#F2F2F7]/50"
              }`}
            >
              {/* 品名型号 with search suggestions */}
              <td className="relative px-2 py-1.5 align-top">
                <textarea
                  rows={2}
                  value={item.productName}
                  onChange={(e) => handleProductSearch(item.rowId, e.target.value)}
                  placeholder="输入或搜索配件"
                  className="min-h-12 w-full resize-y rounded-md border border-transparent bg-transparent px-1.5 py-1.5 text-[12px] leading-4 transition-colors placeholder:text-[#C7C7CC] focus:border-[#007AFF] focus:bg-white focus:outline-none xl:text-[13px]"
                />
                {suggestions && suggestions.rowId === item.rowId && (
                  <div className="absolute left-2 right-2 top-full z-20 bg-white border border-[#E5E5EA]/60 rounded-lg shadow-lg max-h-[200px] overflow-y-auto">
                    {suggestions.matches.slice(0, 6).map((acc) => (
                      <button
                        key={acc.id}
                        type="button"
                        onClick={() => selectAccessory(item.rowId, acc)}
                        className="w-full text-left px-3 py-2 text-[13px] hover:bg-[#F2F2F7] transition-colors border-b border-[#E5E5EA]/30 last:border-b-0"
                      >
                        <span className="font-medium text-[#1C1C1E]">{acc.name}</span>
                        <span className="ml-2 text-[#8E8E93] text-[11px]">
                          {acc.category || "未分类"} / {acc.unit || "m2"} / ¥{acc.unitPrice ?? 0}
                        </span>
                      </button>
                    ))}
                  </div>
                )}
              </td>
              {/* 宽 */}
              <td className="px-1 py-1.5 align-top">
                <input
                  type="number"
                  step="1"
                  value={item.width ?? ""}
                  onChange={(e) => updateItem(item.rowId, "width", e.target.value ? Number(e.target.value) : null)}
                  className="w-full min-w-0 rounded-md border border-transparent bg-transparent px-1 py-1.5 text-[12px] transition-colors focus:border-[#007AFF] focus:bg-white focus:outline-none xl:text-[13px]"
                />
              </td>
              {/* 高 */}
              <td className="px-1 py-1.5 align-top">
                <input
                  type="number"
                  step="1"
                  value={item.height ?? ""}
                  onChange={(e) => updateItem(item.rowId, "height", e.target.value ? Number(e.target.value) : null)}
                  className="w-full min-w-0 rounded-md border border-transparent bg-transparent px-1 py-1.5 text-[12px] transition-colors focus:border-[#007AFF] focus:bg-white focus:outline-none xl:text-[13px]"
                />
              </td>
              {/* 开启方向 */}
              <td className="px-1 py-1.5 align-top">
                <input
                  type="text"
                  value={item.openDirection}
                  onChange={(e) => updateItem(item.rowId, "openDirection", e.target.value)}
                  onBlur={(e) => {
                    const normalized = normalizeOpenDirection(e.target.value);
                    if (normalized !== e.target.value) {
                      updateItem(item.rowId, "openDirection", normalized);
                    }
                  }}
                  placeholder="如: 内右开"
                  className="w-full min-w-0 rounded-md border border-transparent bg-transparent px-1 py-1.5 text-[12px] transition-colors placeholder:text-[#C7C7CC] focus:border-[#007AFF] focus:bg-white focus:outline-none xl:text-[13px]"
                />
              </td>
              {/* 单位 */}
              <td className="px-1 py-1.5 align-top">
                <input
                  type="text"
                  value={item.unit}
                  onChange={(e) => updateItem(item.rowId, "unit", e.target.value)}
                  list={unitOptionsId}
                  className="w-full min-w-0 rounded-md border border-transparent bg-transparent px-1 py-1.5 text-[12px] transition-colors focus:border-[#007AFF] focus:bg-white focus:outline-none xl:text-[13px]"
                />
              </td>
              {/* 数量 */}
              <td className="px-1 py-1.5 align-top">
                <input
                  type="number"
                  step="0.0001"
                  value={item.quantity ?? quoteItemQuantityText(item)}
                  onChange={(e) => updateItem(item.rowId, "quantity", e.target.value ? Number(e.target.value) : null)}
                  placeholder="自动"
                  title={item.quantity === null || item.quantity === undefined ? "自动计算数量" : "手动数量"}
                  className="w-full min-w-0 rounded-md border border-transparent bg-transparent px-1 py-1.5 text-[12px] transition-colors placeholder:text-[#C7C7CC] focus:border-[#007AFF] focus:bg-white focus:outline-none xl:text-[13px]"
                />
              </td>
              {/* 单价 */}
              <td className="px-1 py-1.5 align-top">
                <input
                  type="number"
                  step="0.01"
                  value={item.unitPrice || ""}
                  onChange={(e) => updateItem(item.rowId, "unitPrice", e.target.value ? Number(e.target.value) : 0)}
                  className="w-full min-w-0 rounded-md border border-transparent bg-transparent px-1 py-1.5 text-[12px] transition-colors focus:border-[#007AFF] focus:bg-white focus:outline-none xl:text-[13px]"
                />
              </td>
              <td className="break-all px-1 py-3 text-right align-top font-medium tabular-nums text-[#1C1C1E]">
                {quoteItemAmountText(item)}
              </td>
              <td className="px-1 py-2 align-top">
                <div className="flex h-7 items-center justify-center gap-0.5">
                  <span
                    draggable
                    onDragStart={(event) => handleDragStart(event, item.rowId)}
                    onDragEnd={handleDragEnd}
                    aria-hidden="true"
                    tabIndex={-1}
                    title="拖动排序"
                    className="flex h-7 w-6 shrink-0 cursor-grab select-none items-center justify-center rounded-md text-[#8E8E93] hover:bg-[#E5E5EA]/70 hover:text-[#1C1C1E] active:cursor-grabbing"
                  >
                    <GripVertical size={14} aria-hidden="true" />
                  </span>
                  <button
                    type="button"
                    onClick={() => moveRow(index, index - 1)}
                    disabled={index === 0}
                    aria-label={`上移第 ${index + 1} 行`}
                    title="上移"
                    className="flex h-7 w-6 shrink-0 items-center justify-center rounded-md text-[#636366] hover:bg-[#E5E5EA]/70 hover:text-[#1C1C1E] disabled:cursor-not-allowed disabled:opacity-25"
                  >
                    <ArrowUp size={14} aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    onClick={() => moveRow(index, index + 1)}
                    disabled={index === items.length - 1}
                    aria-label={`下移第 ${index + 1} 行`}
                    title="下移"
                    className="flex h-7 w-6 shrink-0 items-center justify-center rounded-md text-[#636366] hover:bg-[#E5E5EA]/70 hover:text-[#1C1C1E] disabled:cursor-not-allowed disabled:opacity-25"
                  >
                    <ArrowDown size={14} aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    onClick={() => removeRow(item.rowId)}
                    disabled={items.length <= 1}
                    aria-label={`删除第 ${index + 1} 行`}
                    title="删除"
                    className="flex h-7 w-6 shrink-0 items-center justify-center rounded-md text-[#FF3B30] hover:bg-[#FF3B30]/10 disabled:cursor-not-allowed disabled:opacity-25"
                  >
                    <Trash2 size={14} aria-hidden="true" />
                  </button>
                </div>
              </td>
            </tr>
          ))}
        </tbody>
        <tfoot>
          <tr className="border-t-2 border-[#1C1C1E] bg-[#F2F2F7]/70">
            <td colSpan={7} className="px-3 py-2 text-right text-[13px] font-semibold text-[#1C1C1E]">单樘合计</td>
            <td className="px-4 py-2 text-right text-[14px] font-semibold tabular-nums text-[#1C1C1E]">{totalAmount}</td>
            <td />
          </tr>
        </tfoot>
      </table>
      <button
        type="button"
        onClick={addRow}
        className="mt-2 rounded-lg border border-dashed border-[#C7C7CC] px-3 py-1.5 text-[12px] font-medium text-[#007AFF] hover:border-[#007AFF] hover:bg-[#007AFF]/5"
      >
        + 添加明细
      </button>
      <datalist id={unitOptionsId}>
        {UNIT_OPTIONS.map((u) => (
          <option key={u} value={u} />
        ))}
      </datalist>
    </div>
  );
}
