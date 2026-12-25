"use client";

import { memo, useState, useEffect, useRef } from "react";
import type { DoorFormData } from "@/lib/types";
import {
  DOOR_TYPES, KX_OPTIONS, NK_OPTIONS, THRESHOLD_OPTIONS,
  QC_OPTIONS, QC_SHAPE_OPTIONS, BZ_OPTIONS, HYSL_OPTIONS,
  MATERIALS, MATERIAL_THICKNESSES, PRODUCT_NAMES, ORDER_TITLES, HANDLES, LOCKS, FINGERPRINT_LOCKS, HINGES, GLASS_SPECS, COLOR_PRESETS,
  TRIM_STYLES, DOOR_STYLES, DOOR_PANEL_STYLES, DOOR_PANEL_PRESETS, PANEL_FILL_OPTIONS, GLASS_LINE_STYLES,
} from "@/lib/types";
import { loadDropdownOptions } from "@/lib/api";
import { calculateDoorAreas, openingDimensions } from "@/lib/doorAreas";
import { GLASS_LINE_STYLE_LABELS, panelGlassControlScope } from "@/lib/glassPatternControls";
import DoorIntake, { type IntakeSource } from "@/components/DoorIntake";
import { PartField, type ReferenceEditor } from "@/components/DoorReferences";
import LubanRulerModal from "@/components/LubanRulerModal";
import DiscPanelFields from "@/components/DiscPanelFields";
import ReferencePatternField from "@/components/patterns/ReferencePatternField";
import { applyTrimRecommendations, automaticWorkshopNotes, trimRecommendationWarnings } from "@/lib/workshopRules";
import { REFERENCE_STYLE, type PatternSlot } from "@/lib/referencePatternTypes";
import { lubanResult, LUBAN_RULER_VERSIONS, DEFAULT_LUBAN_RULER_KIND, type LubanRulerKind } from "@/lib/lubanRuler";

interface Props {
  data: DoorFormData;
  onChange: (data: DoorFormData) => void;
  intake?: IntakeSource;
  readOnly?: boolean;
  children?: React.ReactNode;
}

const HEQI = "赫奇、98、97型材";
const frameProfiles: Record<string, string> = {
  [HEQI]: "53/85",
  "46型材": "47/64",
  "王华常规型材": "45/65",
};

function DimensionMarks({ kind, face, width, height, markWidth, markHeight, onChange }: {
  kind: "见光" | "内空"; face: string; width: number; height: number;
  markWidth: boolean; markHeight: boolean; onChange: (width: boolean, height: boolean) => void;
}) {
  return (
    <div className="mt-3 border-t border-[#E5E5EA] pt-2.5 text-[13px]">
      <div className="flex items-center justify-between gap-2">
        <label className="flex cursor-pointer items-center gap-2 font-medium">
          <input type="checkbox" className="size-4" checked={markWidth && markHeight}
            ref={el => { if (el) el.indeterminate = markWidth !== markHeight; }}
            onChange={e => onChange(e.target.checked, e.target.checked)} />
          标注{kind}尺寸
        </label>
        <span className="text-xs text-[#636366]">{face}</span>
      </div>
      <div className="mt-1.5 grid grid-cols-2 gap-3">
        {[width, height].map((value, index) => (
          <label key={index} className="flex cursor-pointer flex-wrap items-center gap-x-1.5 py-1">
            <input type="checkbox" className="size-4" checked={index ? markHeight : markWidth}
              onChange={e => index ? onChange(markWidth, e.target.checked) : onChange(e.target.checked, markHeight)} />
            {kind}{index ? "高" : "宽"}
            <span className="ml-auto font-medium tabular-nums">{value > 0 ? Number(value.toFixed(2)) + " mm" : "--"}</span>
          </label>
        ))}
      </div>
    </div>
  );
}

function LubanInlineResult({ label, value, kind }: { label: string; value: number; kind: LubanRulerKind }) {
  const result = lubanResult(value, kind);
  if (!result || value <= 0) {
    return <div className="mt-1.5 text-[11px] text-[#8E8E93]">{label}：未计算</div>;
  }
  return (
    <div className={`mt-1.5 flex min-h-8 items-center gap-2 rounded-md px-2.5 py-1.5 text-[11px] ${result.auspicious ? "bg-[#34C759]/10 text-[#248A3D]" : "bg-[#FF3B30]/10 text-[#C9342D]"}`}>
      <span className="tabular-nums">{label} {Number(value.toFixed(1))}mm</span>
      <strong className="text-[15px]">{result.bigWord}</strong>
      <span>{result.smallWord} · {result.auspicious ? "吉" : "凶"}</span>
    </div>
  );
}

const Input = memo(function Input({ field, label, value, onChange, placeholder, type = "text", required }: {
  field?: keyof DoorFormData; label: string; value: string | number; onChange: (v: string) => void;
  placeholder?: string; type?: string; required?: boolean;
}) {
  return (
    <div>
      <label className="block text-[13px] font-medium text-[#8E8E93] mb-0.5">
        {required && <span className="text-[#FF3B30] mr-0.5">*</span>}{label}
      </label>
      <input
        data-door-field={field}
        type={type}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        className="w-full px-3 py-2 text-sm rounded-md bg-[#FAFAFC] border border-[#C7C7CC] outline-none transition-all duration-200 focus:border-[#007AFF] focus:bg-white focus:shadow-[0_0_0_3px_rgba(0,122,255,0.15)]"
      />
    </div>
  );
});

const Select = memo(function Select({ field, label, value, options, optionLabels, onChange, required }: {
  field?: keyof DoorFormData; label: string; value: string; options: string[]; onChange: (v: string) => void; required?: boolean;
  optionLabels?: Record<string, string>;
}) {
  return (
    <div>
      <label className="block text-[13px] font-medium text-[#8E8E93] mb-0.5">
        {required && <span className="text-[#FF3B30] mr-0.5">*</span>}{label}
      </label>
      <select
        data-door-field={field}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="w-full px-3 py-2 text-sm rounded-md bg-[#FAFAFC] border border-[#C7C7CC] outline-none transition-all duration-200 focus:border-[#007AFF] focus:bg-white focus:shadow-[0_0_0_3px_rgba(0,122,255,0.15)]"
      >
        {options.map((o) => <option key={o} value={o}>{optionLabels?.[o] ?? o}</option>)}
      </select>
    </div>
  );
});

const Checkbox = memo(function Checkbox({ label, checked, onChange }: {
  label: string; checked: boolean; onChange: (v: boolean) => void;
}) {
  return (
    <label className="flex items-center gap-2 text-[13px] font-medium text-[#8E8E93] cursor-pointer">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="w-4 h-4" />
      {label}
    </label>
  );
});

const Card = memo(function Card({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="door-form-section" data-door-section={title}>
      <h4 className="door-form-section__title">{title}</h4>
      {children}
    </section>
  );
});

const Combobox = memo(function Combobox({ field, label, value, options, onChange, required, editor }: {
  editor?: ReferenceEditor;
  field?: keyof DoorFormData; label: string; value: string; options: string[]; onChange: (v: string) => void; required?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [inputValue, setInputValue] = useState(value);
  const [filtering, setFiltering] = useState(false);
  const wrapperRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => setInputValue(value), 0);
    return () => window.clearTimeout(timer);
  }, [value]);

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (wrapperRef.current && !wrapperRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, []);

  const filtered = filtering
    ? options.filter((o) => o.toLowerCase().includes(inputValue.toLowerCase()))
    : options;

  const control = (
    <div ref={wrapperRef} className="relative">
      <label className="block text-[13px] font-medium text-[#8E8E93] mb-0.5">
        {required && <span className="text-[#FF3B30] mr-0.5">*</span>}{label}
      </label>
      <input
        data-door-field={field}
        ref={inputRef}
        type="text"
        value={inputValue}
        onFocus={() => { setFiltering(false); setOpen(true); }}
        onClick={() => { setFiltering(false); setOpen(true); }}
        onChange={(e) => { setInputValue(e.target.value); onChange(e.target.value); setFiltering(true); setOpen(true); }}
        onKeyDown={(e) => { if (e.key === "Escape" || e.key === "Enter") { setOpen(false); inputRef.current?.blur(); } }}
        className="w-full px-3 py-2 text-sm rounded-md bg-[#FAFAFC] border border-[#C7C7CC] outline-none transition-all duration-200 focus:border-[#007AFF] focus:bg-white focus:shadow-[0_0_0_3px_rgba(0,122,255,0.15)]"
      />
      {open && filtered.length > 0 && (
        <ul className="absolute z-20 left-0 right-0 mt-1 max-h-48 overflow-y-auto bg-white border border-[#C7C7CC] rounded-md shadow-lg">
          {filtered.map((o) => (
            <li key={o} onMouseDown={(e) => { e.preventDefault(); setInputValue(o); onChange(o); setFiltering(false); setOpen(false); }}
              className="px-3 py-2 text-sm cursor-pointer hover:bg-[#F2F2F7] transition-colors">
              {o}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
  return editor && (field === "zmks" || field === "fmks" || field === "zmls")
    ? <PartField editor={editor} part={field}>{control}</PartField>
    : control;
});

const DoorForm = memo(function DoorForm({ intake, data, onChange, readOnly, children }: Props) {
  const [opts, setOpts] = useState<Record<string, string[]> | null>(null);
  const [lubanOpen, setLubanOpen] = useState(false);
  const [lubanKind, setLubanKind] = useState<LubanRulerKind>(DEFAULT_LUBAN_RULER_KIND);

  useEffect(() => {
    loadDropdownOptions().then(setOpts);
  }, []);

  const o = (key: string, fallback: string[]) => {
    const configured = opts?.[key] || [];
    return Array.from(new Set([...fallback, ...configured])).filter(Boolean);
  };
  const frontOnlyHandles = new Set(["凹槽拉手", "凹槽拉手+灯带"]);

  const set = <K extends keyof DoorFormData>(key: K, value: DoorFormData[K]) => {
    onChange(applyTrimRecommendations(data, { ...data, [key]: value }, key));
  };
  const toggleOpening = (
    current: string,
    option: string,
    first: string,
    second: string,
    combined: string,
  ) => {
    let hasFirst = current === combined || current.includes(first);
    let hasSecond = current === combined || current.includes(second);
    if (option === first) hasFirst = !hasFirst;
    if (option === second) hasSecond = !hasSecond;
    if (hasFirst && hasSecond) return combined;
    if (hasFirst) return first;
    if (hasSecond) return second;
    return "";
  };
  const setField = (key: keyof DoorFormData, value: string | number | boolean) => {
    onChange({ ...data, [key]: value });
  };
  const {
    frameWidth,
    frameHeight,
    frameArea,
    hasFrontOuter,
    hasInnerTrim,
    outerWidth,
    outerHeight,
    outerArea,
    frontTrimArea,
    backTrimArea,
  } = calculateDoorAreas(data);
  const openings = openingDimensions(data);
  const { lightWidth: calculatedLightWidth, lightHeight: calculatedLightHeight } = openings;
  const fourLeaf = ["四开门", "折叠四开门"].includes(data.door_type);
  const legacyLight = Boolean((data.use_light_size && !fourLeaf) || data.mark_light_size);
  const markLightWidth = data.mark_light_width ?? legacyLight;
  const markLightHeight = data.mark_light_height ?? legacyLight;
  const markScope = fourLeaf ? "中门 · " : "";
  const panelStyle = data.door_panel_style || "无造型";
  const simpleProducts = ["牌匾", "铝艺栅栏", "雨棚", "其他"];
  const isSimpleProduct = simpleProducts.includes(data.product_name);
  const usesLengthDimension = ["雨棚", "牌匾", "其他"].includes(data.product_name);
  const blankOpeningProducts = ["平移门", "地弹簧门", "天弹簧门", ...simpleProducts];
  const withProductName = (product_name: string): DoorFormData => {
    if (product_name === "平移门") {
      return {
        ...data,
        product_name,
        sel_kx: "", sel_nk: "",
        door_type: "两定两开",
        has_pillar: false,
        fw_left_str: "55/55", fw_right_str: "55/55", fw_top_str: "235/235",
        threshold_type: "吊脚", has_dj: true, dj_height: 10,
        sliding_overlap: Number(data.sliding_overlap || 45),
      };
    }
    if (["地弹簧门", "天弹簧门"].includes(product_name)) {
      return {
        ...data,
        product_name,
        sel_kx: "", sel_nk: "",
        fw_left_str: "55/55", fw_right_str: "55/55", fw_top_str: "55/55",
        threshold_type: "吊脚", has_dj: true, dj_height: 10,
        sel_hys: product_name === "天弹簧门" ? "天弹簧" : "地弹簧",
      };
    }
    if (product_name === "庭院门") {
      return {
        ...data,
        product_name,
        sel_kx: data.sel_kx, sel_nk: data.sel_nk,
        left_gap: 0, right_gap: 0, top_gap: 0, bottom_gap: 0,
        fw_top_str: "0", threshold_type: "吊脚", has_dj: true, dj_height: Number.isFinite(data.dj_height) ? data.dj_height : 30,
      };
    }
    if (simpleProducts.includes(product_name)) {
      return { ...data, product_name, sel_kx: "", sel_nk: "" };
    }
    if (["庭院门", ...blankOpeningProducts].includes(data.product_name)) {
      // 离开专用产品时恢复普通门的开向、门缝和门框参数。
      return applyFrameDefaults({
        ...data,
        product_name,
        sel_kx: data.sel_kx, sel_nk: data.sel_nk,
        left_gap: 2, right_gap: 2, top_gap: 3, bottom_gap: 5, middle_gap: 2,
        threshold_type: "高低槛", th_str: "55/75", has_dj: false, dj_height: 0,
      });
    }
    return { ...data, product_name };
  };
  const panelPreset = data.panel_preset || "";
  const hasChildPanel = ["子母门", "两定两开", "四开门", "折叠四开门"].includes(data.door_type);
  const childPanelStyles = ["", ...DOOR_PANEL_STYLES];
  const usesOffsetX = (style: string) => ["两列式布局", "H型布局", "H+型布局"].includes(style);
  const usesThreeColumnPanel = (style: string) => style === "三列式布局";
  const usesHorizontalPanel = (style: string) => ["两横式", "三横式"].includes(style);
  const usesHPanel = (style: string) => ["H型布局", "H+型布局"].includes(style);
  const usesHPlusPanel = (style: string) => style === "H+型布局";
  const usesDiscPanel = (style: string) => style === "圆盘造型";
  const usesFourSideDiagonal = (style: string) => style === "四边对角线条";
  const usesThreeSideDiagonal = (style: string) => style === "三边对角线条";
  const panelPresetSummary: Record<string, string> = {
    "紫荆花款": "正面：A区紫荆花150mm + B区竖条；反面：锁边A区空白180mm + B区竖条100mm。",
    "钱币款": "正面：A区钱币款150mm + B区竖条；反面：锁边A区空白180mm + B区竖条100mm。",
    "竖条款": "正面：A区空白150mm + B区竖条；反面：锁边A区空白180mm + B区竖条100mm。",
    "流星雨款": "正面：A区流星雨150mm + B区斜实虚；反面：锁边A区空白180mm + B区竖条100mm。",
    "四方纳福款": "正面：A区四方纳福150mm + B区正实虚；反面：锁边A区空白180mm + B区竖条100mm。",
  };
  const applyPanelPreset = (preset: string) => {
    const frontFillA: Record<string, string> = {
      "紫荆花款": "紫荆花",
      "钱币款": "钱币款",
      "竖条款": "",
      "流星雨款": "流星雨",
      "四方纳福款": "四方纳福",
    };
    const frontFillB: Record<string, string> = {
      "紫荆花款": "竖条",
      "钱币款": "竖条",
      "竖条款": "竖条",
      "流星雨款": "斜实虚",
      "四方纳福款": "正实虚",
    };
    if (!preset) {
      onChange({ ...data, panel_preset: "" });
      return;
    }
    onChange({
      ...data,
      panel_preset: preset,
      back_panel_same_as_front: false,
      door_panel_style: "两列式布局",
      panel_lock_offset_x: 150,
      panel_fill_a: frontFillA[preset] || "",
      panel_fill_b: frontFillB[preset] || "",
      panel_fill_c: "",
      back_door_panel_style: "三列式布局",
      back_panel_three_col_a: 180,
      back_panel_three_col_b: 100,
      back_panel_three_col_c: 0,
      back_panel_fill_a: "",
      back_panel_fill_b: "竖条",
      back_panel_fill_c: "",
    });
  };
  const applyFrameDefaults = (next: DoorFormData): DoorFormData => {
    const profile = frameProfiles[next.frame_process];
    if (profile && next.frame_process === data.frame_process && next.product_name === data.product_name) return next;
    if (profile || next.frame_process === "老工艺") {
      const section = profile || "55/70";
      return {
        ...next,
        fw_left_str: section,
        fw_right_str: section,
        fw_top_str: section,
        th_str: section,
        threshold_type: "高低槛",
        has_dj: false,
      };
    }
    if (next.door_type === "单门") {
      const rightOpen = !next.sel_kx.includes("左开");
      return {
        ...next,
        fw_left_str: rightOpen ? "55/85" : "55/62",
        fw_right_str: rightOpen ? "55/62" : "55/85",
        fw_top_str: "55/75",
        th_str: "55/75",
      };
    }
    if (["对开门", "子母门", "两定两开", "四开门", "折叠四开门"].includes(next.door_type)) {
      return { ...next, fw_left_str: "55/62", fw_right_str: "55/62", fw_top_str: "55/75", th_str: "55/75" };
    }
    return next;
  };
  const prepareIntake = (fields: Partial<DoorFormData>) => {
    const base = fields.product_name && fields.product_name !== data.product_name ? withProductName(fields.product_name) : data;
    let next = { ...base, ...fields };
    if (fields.light_w && fields.light_h) next.use_light_size = true;
    if (fields.dw && fields.dh) next.use_light_size = false;
    if (fields.has_outer) {
      next.has_outer_portal = next.has_outer_portal2 = next.has_outer_landscape = false;
    }
    if ((next.door_type !== data.door_type || next.sel_kx !== data.sel_kx)
      && !["庭院门", ...blankOpeningProducts].includes(next.product_name)) {
      next = applyFrameDefaults(next);
    }
    return applyTrimRecommendations(data, next);
  };

  const switchFrameProcess = (nextProcess: string) => {
    if (nextProcess === data.frame_process) return;
    // 工艺切换时只记忆三边框，旧草稿中的下槛设置也不应覆盖目标工艺的下框。
    const next = applyFrameDefaults({ ...data, frame_process: nextProcess, threshold_type: "高低槛", has_dj: false, dj_height: 0 });
    const settings = { fw_left_str: data.fw_left_str, fw_right_str: data.fw_right_str, fw_top_str: data.fw_top_str };
    if (frameProfiles[data.frame_process]) {
      next.profile_settings = { ...data.profile_settings, [data.frame_process]: settings };
    } else {
      next[data.frame_process === "老工艺" ? "old_frame_settings" : "new_frame_settings"] = settings;
    }
    const saved = frameProfiles[nextProcess] ? data.profile_settings?.[nextProcess]
      : nextProcess === "老工艺" ? data.old_frame_settings : data.new_frame_settings;
    for (const key of ["fw_left_str", "fw_right_str", "fw_top_str"] as const) {
      if (typeof saved?.[key] === "string") next[key] = saved[key];
    }
    onChange(next);
  };

  const renderPanelControls = ({
    title,
    styleKey,
    style,
    styleOptions,
    lockKey,
    hingeKey,
    middleKey,
    plusAKey,
    plusBKey,
    threeAKey,
    threeBKey,
    threeCKey,
    horizontalAKey,
    horizontalBKey,
    fillAKey,
    fillBKey,
    fillCKey,
    discRadiusKey,
    borderInsetKey,
    threeSideLockOffsetKey,
    threeSideInsetKey,
    b2GlassStyleKey,
    b4GlassStyleKey,
    insetKey,
    spacingKey,
  }: {
    title: string;
    styleKey: keyof DoorFormData;
    style: string;
    styleOptions: string[];
    lockKey: keyof DoorFormData;
    hingeKey: keyof DoorFormData;
    middleKey: keyof DoorFormData;
    plusAKey: keyof DoorFormData;
    plusBKey: keyof DoorFormData;
    threeAKey: keyof DoorFormData;
    threeBKey: keyof DoorFormData;
    threeCKey: keyof DoorFormData;
    horizontalAKey: keyof DoorFormData;
    horizontalBKey: keyof DoorFormData;
    fillAKey: keyof DoorFormData;
    fillBKey: keyof DoorFormData;
    fillCKey: keyof DoorFormData;
    discRadiusKey: keyof DoorFormData;
    borderInsetKey: keyof DoorFormData;
    threeSideLockOffsetKey: keyof DoorFormData;
    threeSideInsetKey: keyof DoorFormData;
    b2GlassStyleKey: keyof DoorFormData;
    b4GlassStyleKey: keyof DoorFormData;
    insetKey?: keyof DoorFormData;
    spacingKey?: keyof DoorFormData;
  }) => {
    const scope = panelGlassControlScope(
      style, String(data[b2GlassStyleKey] || "无线条"), String(data[b4GlassStyleKey] || "无线条"),
    );
    const referenceSlot = String(b2GlassStyleKey).replace("_glass_style", "") as PatternSlot;
    return (
    <div className="col-span-2 rounded-lg border border-[#E5E5EA] bg-[#FAFAFC] p-3">
      <div className="grid grid-cols-2 gap-3">
        {/* 第一行：门板样式选择 */}
        <div className="col-span-2">
          <Select
            label={`${title}样式`}
            value={style}
            options={styleOptions}
            onChange={(v) => setField(styleKey, v)}
          />
        </div>
        {/* 左侧：宽（尺寸参数） */}
        {usesDiscPanel(style) && <DiscPanelFields title={title} radiusKey={discRadiusKey} data={data} onChange={onChange} />}
        <div className="space-y-3">
          {usesThreeColumnPanel(style) && (
            <>
              <Input
                label={`${title}A锁边区宽(mm)`}
                value={(data[threeAKey] as number) ?? 0}
                type="number"
                onChange={(v) => setField(threeAKey, Number(v))}
              />
              <Input
                label={`${title}B中间区宽(mm)`}
                value={(data[threeBKey] as number) ?? 0}
                type="number"
                onChange={(v) => setField(threeBKey, Number(v))}
              />
              <Input
                label={`${title}C合页区宽(mm)`}
                value={(data[threeCKey] as number) ?? 0}
                type="number"
                onChange={(v) => setField(threeCKey, Number(v))}
              />
            </>
          )}
          {usesHorizontalPanel(style) && (
            <>
              <Input
                label={`${title}A区高度(mm)`}
                value={(data[horizontalAKey] as number) ?? 1000}
                type="number"
                onChange={(v) => setField(horizontalAKey, Number(v))}
              />
              {style === "三横式" && (
                <Input
                  label={`${title}B区高度(mm)`}
                  value={(data[horizontalBKey] as number) ?? 300}
                  type="number"
                  onChange={(v) => setField(horizontalBKey, Number(v))}
                />
              )}
            </>
          )}
          {/* 偏移参数区：淡色背景区分 */}
          {(usesOffsetX(style) || usesHPanel(style) || usesHPlusPanel(style)) && (
            <div className="rounded-md bg-[#EAF3FF] p-2 space-y-3">
              {usesOffsetX(style) && (
                <Input
                  label={`${title}锁边偏移X(mm)`}
                  value={(data[lockKey] as number) ?? 180}
                  type="number"
                  onChange={(v) => setField(lockKey, Number(v))}
                />
              )}
              {usesHPanel(style) && (
                <>
                  <Input
                    label={`${title}合页边偏移Y(mm)`}
                    value={(data[hingeKey] as number) ?? 100}
                    type="number"
                    onChange={(v) => setField(hingeKey, Number(v))}
                  />
                  <Input
                    label={`${title}中区上下偏移Z(mm)`}
                    value={(data[middleKey] as number) ?? 180}
                    type="number"
                    onChange={(v) => setField(middleKey, Number(v))}
                  />
                </>
              )}
              {usesHPlusPanel(style) && (
                <>
                  <Input
                    label={`${title}H+上偏移A(mm)`}
                    value={(data[plusAKey] as number) ?? 350}
                    type="number"
                    onChange={(v) => setField(plusAKey, Number(v))}
                  />
                  <Input
                    label={`${title}H+上偏移B(mm)`}
                    value={(data[plusBKey] as number) ?? 100}
                    type="number"
                    onChange={(v) => setField(plusBKey, Number(v))}
                  />
                </>
              )}
            </div>
          )}
          {usesFourSideDiagonal(style) && (
            <Input
              label={`${title}外边距(mm)`}
              value={(data[borderInsetKey] as number) ?? 30}
              type="number"
              onChange={(v) => setField(borderInsetKey, Number(v))}
            />
          )}
          {usesThreeSideDiagonal(style) && (
            <>
              <Input
                label={`${title}锁边偏移(mm)`}
                value={(data[threeSideLockOffsetKey] as number) ?? 150}
                type="number"
                onChange={(v) => setField(threeSideLockOffsetKey, Number(v))}
              />
              <Input
                label={`${title}上下及合页边宽度(mm)`}
                value={(data[threeSideInsetKey] as number) ?? 60}
                type="number"
                onChange={(v) => setField(threeSideInsetKey, Number(v))}
              />
            </>
          )}
        </div>
        {/* 右侧：填充选项 + B2/B4 玻璃线条（放在偏移数据的右侧）+ 玻璃线条边距/间距 */}
        <div className="space-y-3">
          {(["大板布局", "两列式布局", "三列式布局", "两横式", "三横式"].includes(style)) && (
            <>
              <Select
                label={`${title}A区填充`}
                value={(data[fillAKey] as string) || ""}
                options={PANEL_FILL_OPTIONS}
                onChange={(v) => setField(fillAKey, v)}
              />
              {style !== "大板布局" && <Select
                  label={`${title}B区填充`}
                  value={(data[fillBKey] as string) || ""}
                  options={PANEL_FILL_OPTIONS}
                  onChange={(v) => setField(fillBKey, v)}
                />}
              {(style === "三列式布局" || style === "三横式") && (
                <Select
                  label={`${title}C区填充`}
                  value={(data[fillCKey] as string) || ""}
                  options={PANEL_FILL_OPTIONS}
                  onChange={(v) => setField(fillCKey, v)}
                />
              )}
            </>
          )}
          {(usesFourSideDiagonal(style) || usesThreeSideDiagonal(style)) && (
            <Select
              label={`${title}内部填充`}
              value={(data[fillAKey] as string) || ""}
              options={PANEL_FILL_OPTIONS}
              onChange={(v) => setField(fillAKey, v)}
            />
          )}
          {usesHPanel(style) && (
            <>
              <Select
                label={`${title}B2`}
                value={(data[b2GlassStyleKey] as string) || "无线条"}
                options={data.reference_patterns?.[referenceSlot] ? [...GLASS_LINE_STYLES, REFERENCE_STYLE] : GLASS_LINE_STYLES}
                optionLabels={GLASS_LINE_STYLE_LABELS}
                onChange={(v) => setField(b2GlassStyleKey, v)}
              />
              <ReferencePatternField data={data} onChange={onChange} slot={referenceSlot} styleKey={b2GlassStyleKey} title={`${title}B2`} readOnly={readOnly} />
              {usesHPlusPanel(style) && (
                <Select
                  label={`${title}B4`}
                  value={(data[b4GlassStyleKey] as string) || "无线条"}
                  options={GLASS_LINE_STYLES}
                  optionLabels={GLASS_LINE_STYLE_LABELS}
                  onChange={(v) => setField(b4GlassStyleKey, v)}
                />
              )}
              {insetKey !== undefined && scope.insetRegions && (
                <Input
                  label={`${title}${scope.insetRegions}玻璃图案外边距(mm)`}
                  value={(data[insetKey] as number) ?? 0}
                  type="number"
                  onChange={(v) => setField(insetKey, Number(v))}
                />
              )}
              {spacingKey !== undefined && scope.spacingRegions && (
                <Input
                  label={`${title}${scope.spacingRegions}${scope.spacingIsBarsOnly ? "竖条间距" : "图案内部线距"}(mm)`}
                  value={(data[spacingKey] as number) ?? 0}
                  type="number"
                  onChange={(v) => setField(spacingKey, Number(v))}
                />
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
  };

  const hardwareSection = (
        <Card title="五金锁具">
          <div className="grid grid-cols-2 gap-3">
            <Combobox editor={intake?.references} field="zmls" label="正面拉手" required value={data.zmls} options={o("HANDLES", HANDLES)} onChange={(v) => set("zmls", v)} />
            <Combobox field="fmls" label="反面拉手" required value={data.fmls} options={o("HANDLES", HANDLES).filter((handle) => !frontOnlyHandles.has(handle))} onChange={(v) => set("fmls", v)} />
            <Combobox field="st_val" label="锁体类型" required value={data.st_val} options={o("LOCKS", LOCKS)} onChange={(v) => set("st_val", v)} />
            <Combobox field="fingerprint_lock" label="指纹锁" required value={data.fingerprint_lock} options={o("FINGERPRINT_LOCKS", FINGERPRINT_LOCKS)} onChange={(v) => set("fingerprint_lock", v)} />
            <Input field="handle_size" label="拉手尺寸" value={data.handle_size} placeholder="如 40*800" onChange={(v) => set("handle_size", v)} />
            <Combobox field="sel_hys" label="开启机构" required value={data.sel_hys} options={o("HINGES", HINGES)} onChange={(v) => set("sel_hys", v)} />
          </div>
          <div className="mt-3 grid grid-cols-2 items-end gap-3">
            <Combobox field="hysl" label="配置数量" value={data.hysl} options={o("HYSL_OPTIONS", HYSL_OPTIONS)} onChange={(v) => set("hysl", v)} />
            <Combobox field="lock_core_height" label="锁芯离地高度(mm)" value={String(data.lock_core_height ?? 1050)} options={["950", "1050", "1150"]} onChange={(v) => set("lock_core_height", v)} />
          </div>
        </Card>
  );
  const panelSection = (
        <Card title="门板设置">
          <div className="grid grid-cols-2 gap-3 mt-4">
            <Select
              label="固定款式"
              value={panelPreset}
              options={DOOR_PANEL_PRESETS}
              onChange={applyPanelPreset}
            />
            {panelPreset ? (
              <div className="col-span-2 rounded-lg border border-[#E5E5EA] bg-[#FAFAFC] p-3 text-sm text-[#3A3A3C]">
                {panelPresetSummary[panelPreset] || "已按固定款式自动套用门板设置。"}
              </div>
            ) : (
              <>
                {renderPanelControls({
                  title: "正面门板",
                  styleKey: "door_panel_style",
                  style: panelStyle,
                  styleOptions: DOOR_PANEL_STYLES,
                  lockKey: "panel_lock_offset_x",
                  hingeKey: "panel_hinge_offset_y",
                  middleKey: "panel_middle_offset_z",
                  plusAKey: "panel_plus_offset_a",
                  plusBKey: "panel_plus_offset_b",
                  threeAKey: "panel_three_col_a",
                  threeBKey: "panel_three_col_b",
                  threeCKey: "panel_three_col_c",
                  horizontalAKey: "panel_horizontal_a_height",
                  horizontalBKey: "panel_horizontal_b_height",
                  fillAKey: "panel_fill_a",
                  fillBKey: "panel_fill_b",
                  fillCKey: "panel_fill_c",
                  discRadiusKey: "panel_disc_radius",
                  borderInsetKey: "panel_border_inset",
                  threeSideLockOffsetKey: "panel_three_side_lock_offset",
                  threeSideInsetKey: "panel_three_side_inset",
                  b2GlassStyleKey: "panel_b2_glass_style",
                  b4GlassStyleKey: "panel_b4_glass_style",
                  insetKey: "glass_line_inset",
                  spacingKey: "glass_line_spacing",
                })}
                <div className="col-span-2 rounded-lg border border-[#E5E5EA] bg-white p-3">
                  <Checkbox
                    label="反面同正面"
                    checked={data.back_panel_same_as_front}
                    onChange={(v) => set("back_panel_same_as_front", v)}
                  />
                  {data.back_panel_same_as_front && (
                    <div className="mt-2 text-xs text-[#8E8E93]">反面沿用正面的全部门板设置，正面修改后会同步生效。</div>
                  )}
                </div>
                {!data.back_panel_same_as_front && renderPanelControls({
                    title: "反面门板",
                    styleKey: "back_door_panel_style",
                    style: data.back_door_panel_style || "无造型",
                    styleOptions: DOOR_PANEL_STYLES,
                    lockKey: "back_panel_lock_offset_x",
                    hingeKey: "back_panel_hinge_offset_y",
                    middleKey: "back_panel_middle_offset_z",
                    plusAKey: "back_panel_plus_offset_a",
                    plusBKey: "back_panel_plus_offset_b",
                    threeAKey: "back_panel_three_col_a",
                    threeBKey: "back_panel_three_col_b",
                    threeCKey: "back_panel_three_col_c",
                    horizontalAKey: "back_panel_horizontal_a_height",
                    horizontalBKey: "back_panel_horizontal_b_height",
                    fillAKey: "back_panel_fill_a",
                    fillBKey: "back_panel_fill_b",
                    fillCKey: "back_panel_fill_c",
                    discRadiusKey: "back_panel_disc_radius",
                    borderInsetKey: "back_panel_border_inset",
                    threeSideLockOffsetKey: "back_panel_three_side_lock_offset",
                    threeSideInsetKey: "back_panel_three_side_inset",
                    b2GlassStyleKey: "back_panel_b2_glass_style",
                    b4GlassStyleKey: "back_panel_b4_glass_style",
                    insetKey: "back_glass_line_inset",
                    spacingKey: "back_glass_line_spacing",
                  })}
                {hasChildPanel && renderPanelControls({
                  title: "子门正面",
                  styleKey: "child_door_panel_style",
                  style: data.child_door_panel_style || "",
                  styleOptions: childPanelStyles,
                  lockKey: "child_panel_lock_offset_x",
                  hingeKey: "child_panel_hinge_offset_y",
                  middleKey: "child_panel_middle_offset_z",
                  plusAKey: "child_panel_plus_offset_a",
                  plusBKey: "child_panel_plus_offset_b",
                  threeAKey: "child_panel_three_col_a",
                  threeBKey: "child_panel_three_col_b",
                  threeCKey: "child_panel_three_col_c",
                  horizontalAKey: "child_panel_horizontal_a_height",
                  horizontalBKey: "child_panel_horizontal_b_height",
                  fillAKey: "child_panel_fill_a",
                  fillBKey: "child_panel_fill_b",
                  fillCKey: "child_panel_fill_c",
                  discRadiusKey: "child_panel_disc_radius",
                  borderInsetKey: "child_panel_border_inset",
                  threeSideLockOffsetKey: "child_panel_three_side_lock_offset",
                  threeSideInsetKey: "child_panel_three_side_inset",
                  b2GlassStyleKey: "child_panel_b2_glass_style",
                  b4GlassStyleKey: "child_panel_b4_glass_style",
                  insetKey: "child_glass_line_inset",
                  spacingKey: "child_glass_line_spacing",
                })}
                {hasChildPanel && (
                  <div className="col-span-2 rounded-lg border border-[#E5E5EA] bg-white p-3">
                    <Checkbox
                      label="子门反面同正面"
                      checked={data.child_back_same_as_front}
                      onChange={(v) => set("child_back_same_as_front", v)}
                    />
                    {data.child_back_same_as_front && (
                      <div className="mt-2 text-xs text-[#8E8E93]">子门反面沿用子门正面的全部设置。</div>
                    )}
                  </div>
                )}
                {hasChildPanel && !data.child_back_same_as_front && renderPanelControls({
                  title: "子门反面",
                  styleKey: "child_back_door_panel_style",
                  style: data.child_back_door_panel_style || "",
                  styleOptions: childPanelStyles,
                  lockKey: "child_back_panel_lock_offset_x",
                  hingeKey: "child_back_panel_hinge_offset_y",
                  middleKey: "child_back_panel_middle_offset_z",
                  plusAKey: "child_back_panel_plus_offset_a",
                  plusBKey: "child_back_panel_plus_offset_b",
                  threeAKey: "child_back_panel_three_col_a",
                  threeBKey: "child_back_panel_three_col_b",
                  threeCKey: "child_back_panel_three_col_c",
                  horizontalAKey: "child_back_panel_horizontal_a_height",
                  horizontalBKey: "child_back_panel_horizontal_b_height",
                  fillAKey: "child_back_panel_fill_a",
                  fillBKey: "child_back_panel_fill_b",
                  fillCKey: "child_back_panel_fill_c",
                  discRadiusKey: "child_back_panel_disc_radius",
                  borderInsetKey: "child_back_panel_border_inset",
                  threeSideLockOffsetKey: "child_back_panel_three_side_lock_offset",
                  threeSideInsetKey: "child_back_panel_three_side_inset",
                  b2GlassStyleKey: "child_back_panel_b2_glass_style",
                  b4GlassStyleKey: "child_back_panel_b4_glass_style",
                  insetKey: "child_back_glass_line_inset",
                  spacingKey: "child_back_glass_line_spacing",
                })}
              </>
            )}
          </div>
        </Card>
  );

  return (
    <div className="door-form grid grid-cols-1 gap-4 xl:grid-cols-3">
      {intake && !readOnly && <DoorIntake {...intake} data={data} onChange={onChange} prepare={prepareIntake} />}
      {/* 左列：订单信息、材质与五金 */}
      <div className="space-y-4">
        <Card title="订单基础信息">
          <div className="grid grid-cols-2 gap-3">
            <Combobox label="订货单抬头" required value={data.order_title} options={ORDER_TITLES} onChange={(v) => set("order_title", v)} />
            <Input field="ddh" label="订单号" value={data.ddh} onChange={(v) => set("ddh", v)} />
            <Input field="dhdw" label="订货单位" required value={data.dhdw} onChange={(v) => set("dhdw", v)} />
            <Input field="gdmc" label="项目名称" value={data.gdmc} onChange={(v) => set("gdmc", v)} />
            <Input field="dhrq" label="交期" type="date" value={(data.dhrq || "").replace(/\./g, "-")} onChange={(v) => set("dhrq", v)} />
            <Input field="sl" label="数量(樘)" required value={data.sl} onChange={(v) => set("sl", v)} />
            <Input label="制单人" value={data.hhxd} onChange={(v) => set("hhxd", v)} />
          </div>
        </Card>

        <Card title="材质与外观">
          <div className="grid grid-cols-2 gap-3">
            <Combobox field="product_name" label="产品名称" required value={data.product_name} options={o("PRODUCT_NAMES", PRODUCT_NAMES)} onChange={v => onChange(withProductName(v))} />
            <Combobox field="material" label="材料" value={data.material} options={o("MATERIAL_THICKNESSES", MATERIAL_THICKNESSES)} onChange={(v) => set("material", v)} />
            {!isSimpleProduct && <>
              <Combobox editor={intake?.references} field="zmks" label="正面款式" required value={data.zmks} options={o("DOOR_STYLES", DOOR_STYLES)} onChange={(v) => set("zmks", v)} />
              <Combobox editor={intake?.references} field="fmks" label="反面款式" required value={data.fmks} options={o("DOOR_STYLES", DOOR_STYLES)} onChange={(v) => set("fmks", v)} />
              <Combobox field="ys" label="颜色" required value={data.ys} options={o("COLOR_PRESETS", COLOR_PRESETS)} onChange={(v) => set("ys", v)} />
              <Combobox field="mshd"
                label="门扇厚度(mm)"
                required
                value={String(data.mshd ?? "")}
                options={["80", "100"]}
                onChange={(v) => set("mshd", v)}
              />
              <Input field="qh" label="墙厚(mm)" value={data.qh} onChange={(v) => set("qh", v)} />
            </>}
            {isSimpleProduct && <Combobox field="ys" label="颜色" required value={data.ys} options={o("COLOR_PRESETS", COLOR_PRESETS)} onChange={(v) => set("ys", v)} />}
          </div>
          {!isSimpleProduct && <div className="mt-3 flex gap-6">
            {o("BZ_OPTIONS", BZ_OPTIONS).map((opt) => (
              <label key={opt} className="flex items-center gap-1.5 text-[13px] font-medium text-[#8E8E93] cursor-pointer">
                <input type="radio" name="bz" checked={data.sel_bz === opt} onChange={() => set("sel_bz", opt)} />
                {opt}
              </label>
            ))}
          </div>}
          {isSimpleProduct && <>
            <div className="mt-3 grid grid-cols-2 gap-3">
              <Input field="dw" label="宽度(mm)" required value={data.dw} type="number" onChange={(v) => set("dw", Number(v))} />
              <Input field="dh" label={`${usesLengthDimension ? "长度" : "高度"}(mm)`} required value={data.dh} type="number" onChange={(v) => set("dh", Number(v))} />
            </div>
            <p className="mt-3 text-[12px] text-[#8E8E93]">牌匾、铝艺栅栏、雨棚、其他只需录入产品名称、材料、颜色、数量和尺寸；其余订货单字段自动以“/”占位。</p>
          </>}
        </Card>
        {!isSimpleProduct && hardwareSection}
      </div>

      {/* 中列：结构 + 尺寸 */}
      {!isSimpleProduct && <div className="space-y-4">
        <Card title="结构与开向">
          <Select field="door_type"
            label="门型"
            value={data.door_type}
            options={o("DOOR_TYPES", DOOR_TYPES)}
            onChange={(v) => onChange(applyFrameDefaults({ ...data, door_type: v }))}
          />
          <div className="mt-3 grid grid-cols-2 gap-3">
            <Select field="frame_assembly" label="框套是否分体" value={data.frame_assembly ?? ""} options={["", "框套一体", "框套分体"]} onChange={(v) => set("frame_assembly", v)} />
            <Select field="installation_method" label="安装方式" value={data.installation_method ?? ""} options={["", "拉片安装", "膨胀螺丝安装"]} onChange={(v) => set("installation_method", v)} />
          </div>
          <div className="mt-3 grid grid-cols-1 gap-3 border-t border-[#E5E5EA] pt-3 sm:grid-cols-2">
            <div data-door-field="sel_kx">
              <div className="mb-2 text-[12px] font-medium text-[#636366]"><span className="mr-0.5 text-[#FF3B30]">*</span>左右开向</div>
              <div className="flex gap-4">
              {o("KX_OPTIONS", KX_OPTIONS).map((opt) => (
                <label key={opt} className="flex items-center gap-1.5 text-[13px] font-medium text-[#8E8E93] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={data.sel_kx === "左右开" || data.sel_kx.includes(opt)}
                    onChange={() => onChange(applyFrameDefaults({
                      ...data,
                      sel_kx: toggleOpening(data.sel_kx, opt, "左开", "右开", "左右开"),
                    }))}
                  />
                  {opt}
                </label>
              ))}
              </div>
            </div>
            <div data-door-field="sel_nk" className="border-t border-[#E5E5EA] pt-3 sm:border-l sm:border-t-0 sm:pl-5 sm:pt-0">
              <div className="mb-2 text-[12px] font-medium text-[#636366]"><span className="mr-0.5 text-[#FF3B30]">*</span>内外开向</div>
              <div className="flex gap-4">
              {o("NK_OPTIONS", NK_OPTIONS).map((opt) => (
                <label key={opt} className="flex items-center gap-1.5 text-[13px] font-medium text-[#8E8E93] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={data.sel_nk === "内外开" || data.sel_nk.includes(opt)}
                    onChange={() => set("sel_nk", toggleOpening(data.sel_nk, opt, "内开", "外开", "内外开"))}
                  />
                  {opt}
                </label>
              ))}
              </div>
            </div>
          </div>
          <div className="flex flex-wrap items-end gap-3 mt-3 [&_label]:whitespace-nowrap [&_input]:shrink-0">
            <Select field="sel_qc" label="气窗" value={data.sel_qc} options={o("QC_OPTIONS", QC_OPTIONS)} onChange={(v) => set("sel_qc", v)} />
            <Checkbox label="门楣" checked={data.has_mm} onChange={(v) => set("has_mm", v)} />
            <Checkbox label="立柱" checked={data.has_pillar} onChange={(v) => onChange({ ...data, has_pillar: v, pillar_width_str: v && (!data.pillar_width_str || data.pillar_width_str === "55/70") ? "55/85" : data.pillar_width_str })} />
            <Checkbox label="连体门" checked={data.is_integrated_door} onChange={(v) => set("is_integrated_door", v)} />
            <Checkbox label="圆弧门" checked={data.is_arch_door} onChange={(v) => set("is_arch_door", v)} />
          </div>
          <div className="grid grid-cols-2 gap-3 mt-3">
            {data.is_arch_door && (
              <Input field="arch_spring_height" label="起弧高度" value={data.arch_spring_height} type="number" onChange={(v) => set("arch_spring_height", Number(v))} />
            )}
            {data.sel_qc !== "无" && (
              <>
                <Input field="qc_height" label="气窗高" value={data.qc_height} type="number" onChange={(v) => set("qc_height", Number(v))} />
                <Select label="气窗形状" value={data.qc_shape} options={QC_SHAPE_OPTIONS} onChange={(v) => onChange({ ...data, qc_shape: v, ...(v !== "矩形气窗" && data.qc_glass_style === REFERENCE_STYLE ? { qc_glass_style: "无线条" } : {}) })} />
                {data.sel_qc === "玻璃" && data.qc_shape === "矩形气窗" && (
                  <div className="space-y-2"><Select label="矩形气窗玻璃线条" value={data.qc_glass_style || "无线条"} options={data.reference_patterns?.transom ? [...GLASS_LINE_STYLES, REFERENCE_STYLE] : GLASS_LINE_STYLES} optionLabels={GLASS_LINE_STYLE_LABELS} onChange={(v) => set("qc_glass_style", v)} />
                    <ReferencePatternField data={data} onChange={onChange} slot="transom" styleKey="qc_glass_style" title="矩形气窗" readOnly={readOnly} />
                  </div>
                )}
              </>
            )}
            <Combobox field="glass_spec" label="玻璃规格" value={data.glass_spec} options={o("GLASS_SPECS", GLASS_SPECS)} onChange={(v) => set("glass_spec", v)} />
            {data.has_mm && (
              <Input label="门楣高" value={data.mm_height} type="number" onChange={(v) => set("mm_height", Number(v))} />
            )}
          </div>
          {data.has_pillar && (
            <Input label="立柱宽(小/大)" value={data.pillar_width_str} onChange={(v) => set("pillar_width_str", v)} />
          )}
          {data.is_integrated_door && (
            <div className="grid grid-cols-2 gap-3 mt-3">
              <Input field="integrated_panel_height" label="封板高度" value={data.integrated_panel_height} type="number" onChange={(v) => set("integrated_panel_height", Number(v))} />
              <Input field="integrated_press_top_rail" label="封板压框尺寸" value={data.integrated_press_top_rail} type="number" onChange={(v) => set("integrated_press_top_rail", Number(v))} />
              <Input field="integrated_glass_height" label="上方玻璃高度" value={data.integrated_glass_height} type="number" onChange={(v) => set("integrated_glass_height", Number(v))} />
            </div>
          )}
        </Card>

        <Card title="尺寸输入中心">
          <div className="flex flex-wrap gap-4">
            <Checkbox label="切换为见光尺寸" checked={data.use_light_size} onChange={(v) => set("use_light_size", v)} />
            <div className="flex items-center gap-1.5">
              <span className="text-[12px] font-medium text-[#8E8E93]">鲁班尺版本</span>
              <select
                value={lubanKind}
                onChange={(e) => setLubanKind(e.target.value as LubanRulerKind)}
                className="rounded-md border border-[#C7C7CC] bg-[#FAFAFC] px-2 py-1.5 text-[12px] text-[#1C1C1E] outline-none focus:border-[#007AFF]"
              >
                {LUBAN_RULER_VERSIONS.map((version) => (
                  <option key={version.key} value={version.key}>{version.label}</option>
                ))}
              </select>
            </div>
            <button
              type="button"
              onClick={() => setLubanOpen(true)}
              className="rounded-md border border-[#007AFF]/30 bg-[#007AFF]/5 px-3 py-1.5 text-[12px] font-medium text-[#007AFF] hover:bg-[#007AFF]/10"
            >
              鲁班尺
            </button>
          </div>
          <div className="grid grid-cols-2 gap-3 mt-3">
            {data.use_light_size ? (
              <>
                <div>
                  <Input field="light_w" label="见光宽(W)" value={data.light_w} type="number" onChange={(v) => set("light_w", Number(v))} />
                </div>
                <div>
                  <Input field="light_h" label="见光高(H)" value={data.light_h} type="number" onChange={(v) => set("light_h", Number(v))} />
                </div>
              </>
            ) : (
              <>
                <div>
                  <Input field="dw" label="总宽(W)" required value={data.dw} type="number" onChange={(v) => set("dw", Number(v))} />
                </div>
                <div>
                  <Input field="dh" label="总高(H)" required value={data.dh} type="number" onChange={(v) => set("dh", Number(v))} />
                </div>
              </>
            )}
          </div>
          {fourLeaf && (
            <Input field="mid_clear_width" label="中门宽（正面）" value={openings.middleFrontWidth ?? 0} type="number"
              onChange={(v) => set("mid_clear_width", Number(v))} />
          )}
          <DimensionMarks kind="见光" face={markScope + openings.lightFace} width={calculatedLightWidth} height={calculatedLightHeight}
            markWidth={markLightWidth} markHeight={markLightHeight}
            onChange={(width, height) => onChange({ ...data, mark_light_width: width, mark_light_height: height, mark_light_size: width && height })} />
          {(markLightWidth || markLightHeight || data.use_light_size) && (
            <div className="grid grid-cols-2 gap-3">
              <div>{(markLightWidth || data.use_light_size) && <LubanInlineResult label="见光宽" value={calculatedLightWidth} kind={lubanKind} />}</div>
              <div>{(markLightHeight || data.use_light_size) && <LubanInlineResult label="见光高" value={calculatedLightHeight} kind={lubanKind} />}</div>
            </div>
          )}
          <DimensionMarks kind="内空" face={markScope + openings.innerFace} width={openings.innerWidth} height={openings.innerHeight}
            markWidth={!!data.mark_inner_width} markHeight={!!data.mark_inner_height}
            onChange={(width, height) => onChange({ ...data, mark_inner_width: width, mark_inner_height: height })} />
          {data.door_type === "子母门" && (
            <Input field="mother_door_width" label="母门单扇宽" value={data.mother_door_width} type="number" onChange={(v) => set("mother_door_width", Number(v))} />
          )}
          {data.door_type === "两定两开" && (
            <Input field="mid_clear_width"
              label="中门内空宽"
              value={openings.middleFrontWidth ?? 0}
              type="number"
              onChange={(v) => set("mid_clear_width", Number(v))}
            />
          )}
          {data.product_name === "平移门" && (
            <Input label="中门重叠尺寸(mm)" value={data.sliding_overlap} type="number" onChange={(v) => set("sliding_overlap", Number(v))} />
          )}
        </Card>

        <details className="door-form-section cursor-pointer">
          <summary className="door-form-section__title mb-0 select-none">
            门缝设置 <span className="text-[13px] font-normal text-[#8E8E93] ml-2">
              {data.left_gap}/{data.right_gap}/{data.top_gap}/{data.bottom_gap}
              {["对开门", "子母门", "四开门", "折叠四开门", "两定两开"].includes(data.door_type) && `/${data.middle_gap}`} mm
            </span>
          </summary>
          <div className="grid grid-cols-2 gap-3 mt-4">
            <Input label="左门缝(mm)" value={data.left_gap} type="number" onChange={(v) => set("left_gap", Number(v))} />
            <Input label="右门缝(mm)" value={data.right_gap} type="number" onChange={(v) => set("right_gap", Number(v))} />
            <Input label="上门缝(mm)" value={data.top_gap} type="number" onChange={(v) => set("top_gap", Number(v))} />
            <Input label="下门缝(mm)" value={data.bottom_gap} type="number" onChange={(v) => set("bottom_gap", Number(v))} />
            {["对开门", "子母门", "四开门", "折叠四开门", "两定两开"].includes(data.door_type) && (
              <Input label="中缝(mm)" value={data.middle_gap} type="number" onChange={(v) => set("middle_gap", Number(v))} />
            )}
          </div>
        </details>


        <Card title="边框与下槛截面">
          <div className="mb-3">
            <div className="mb-1 text-[13px] font-medium text-[#8E8E93]">门框工艺</div>
            <div className="flex flex-wrap gap-x-4 gap-y-2">
              {["新工艺", "老工艺", ...Object.keys(frameProfiles)].map((option) => (
                <label key={option} className="flex cursor-pointer items-center gap-1.5 text-[13px] font-medium text-[#8E8E93]">
                  <input
                    type="radio"
                    name="frame_process"
                    checked={(data.frame_process || "新工艺") === option}
                    onChange={() => switchFrameProcess(option)}
                  />
                  {option}
                </label>
              ))}
            </div>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <Input label="左框宽 (小/大)" value={data.fw_left_str} onChange={(v) => set("fw_left_str", v)} />
            <Input label="右框宽 (小/大)" value={data.fw_right_str} onChange={(v) => set("fw_right_str", v)} />
            <Input label="上框宽 (小/大)" value={data.fw_top_str} onChange={(v) => set("fw_top_str", v)} />
            <Select label="下槛方案" value={data.threshold_type} options={o("THRESHOLD_OPTIONS", THRESHOLD_OPTIONS)} onChange={(v) => {
              onChange({ ...data, threshold_type: v, has_dj: v === "吊脚" });
            }} />
          </div>
          {data.threshold_type === "高低槛" ? (
            <>
              <Input label="下槛高度 (低/高)" value={data.th_str} onChange={(v) => set("th_str", v)} />
              {data.frame_process === HEQI && (
                <div className="mt-2 flex flex-wrap gap-4 text-[13px]">
                  {["53/85", "18/50"].map(value => (
                    <label key={value} className="flex cursor-pointer items-center gap-1.5">
                      <input type="radio" name="heqi_threshold" checked={data.th_str === value} onChange={() => set("th_str", value)} />
                      下框 {value}
                    </label>
                  ))}
                </div>
              )}
            </>
          ) : data.threshold_type === "平底槛" ? (
            <Input label="平底槛厚度(mm)" value={data.pdk} onChange={(v) => set("pdk", v)} />
          ) : (
            <Input field="dj_height" label="吊脚高度(mm)" required value={data.dj_height} type="number" onChange={(v) => {
              onChange({ ...data, dj_height: Number(v), has_dj: true });
            }} />
          )}
        </Card>
      </div>}

      {/* 右列：门板、包套与批注 */}
      {!isSimpleProduct && <div className="space-y-4">
        {panelSection}

        <Card title="包套与附加件">
          <div className="flex flex-wrap gap-4 mb-3">
            <Checkbox label="外包套" checked={data.has_outer} onChange={(v) => onChange(applyTrimRecommendations(data, { ...data, has_outer: v, has_outer_portal: v ? false : data.has_outer_portal, has_outer_portal2: v ? false : data.has_outer_portal2, has_outer_landscape: v ? false : data.has_outer_landscape }))} />
            <Checkbox label="外门头门柱" checked={data.has_outer_portal} onChange={(v) => onChange({ ...data, has_outer_portal: v, has_outer: v ? false : data.has_outer, has_outer_portal2: v ? false : data.has_outer_portal2, has_outer_landscape: v ? false : data.has_outer_landscape })} />
            <Checkbox label="外门头门柱2" checked={data.has_outer_portal2} onChange={(v) => onChange({ ...data, has_outer_portal2: v, has_outer: v ? false : data.has_outer, has_outer_portal: v ? false : data.has_outer_portal, has_outer_landscape: v ? false : data.has_outer_landscape })} />
            <Checkbox label="一门一景" checked={data.has_outer_landscape} onChange={(v) => onChange({ ...data, has_outer_landscape: v, has_outer: v ? false : data.has_outer, has_outer_portal: v ? false : data.has_outer_portal, has_outer_portal2: v ? false : data.has_outer_portal2 })} />
          </div>
          {data.has_outer && (
            <div className="door-form-trim-grid gap-3">
              <Input field="trim_front_in" label="外包套宽" required value={data.trim_front_in} type="number" onChange={(v) => set("trim_front_in", Number(v))} />
              <Input field="overlap_front_lr" label="左右压框" value={data.overlap_front_lr} type="number" onChange={(v) => set("overlap_front_lr", Number(v))} />
              <Input field="overlap_front_top" label="上压框" value={data.overlap_front_top} type="number" onChange={(v) => set("overlap_front_top", Number(v))} />
              <Combobox field="trim_style_outer" label="外包套款式" required value={data.trim_style_outer} options={["", ...o("TRIM_STYLES", TRIM_STYLES)]} onChange={(v) => set("trim_style_outer", v)} />
            </div>
          )}
          {data.has_outer_portal && (
            <div className="door-form-trim-grid gap-3">
              <Input field="outer_portal_pillar_width" label="门柱宽度" required value={data.outer_portal_pillar_width} type="number" onChange={(v) => set("outer_portal_pillar_width", Number(v))} />
              <Input field="outer_portal_header_height" label="门头高度" required value={data.outer_portal_header_height} type="number" onChange={(v) => set("outer_portal_header_height", Number(v))} />
              <Input field="overlap_front_lr" label="左右压框" value={data.overlap_front_lr} type="number" onChange={(v) => set("overlap_front_lr", Number(v))} />
              <Input field="overlap_front_top" label="上压框" value={data.overlap_front_top} type="number" onChange={(v) => set("overlap_front_top", Number(v))} />
            </div>
          )}
          {data.has_outer_portal2 && (
            <div className="door-form-trim-grid gap-3">
              <Input label="门柱宽度" required value={data.outer_portal2_pillar_width} type="number" onChange={(v) => set("outer_portal2_pillar_width", Number(v))} />
              <Input label="门头高度" required value={data.outer_portal2_header_height} type="number" onChange={(v) => set("outer_portal2_header_height", Number(v))} />
              <Input label="左右压框" value={data.outer_portal2_lr_overlap} type="number" onChange={(v) => set("outer_portal2_lr_overlap", Number(v))} />
              <Input label="上压框" value={data.outer_portal2_top_overlap} type="number" onChange={(v) => set("outer_portal2_top_overlap", Number(v))} />
            </div>
          )}
          {data.has_outer_landscape && (
            <div className="grid grid-cols-3 gap-3">
              <Input field="outer_landscape_left_width" label="左景宽度" required value={data.outer_landscape_left_width} type="number" onChange={(v) => set("outer_landscape_left_width", Number(v))} />
              <Input field="outer_landscape_right_width" label="右景宽度" required value={data.outer_landscape_right_width} type="number" onChange={(v) => set("outer_landscape_right_width", Number(v))} />
              <Input field="outer_landscape_top_height" label="上景高度" required value={data.outer_landscape_top_height} type="number" onChange={(v) => set("outer_landscape_top_height", Number(v))} />
              <Input label="左景压框" value={data.outer_landscape_left_overlap} type="number" onChange={(v) => set("outer_landscape_left_overlap", Number(v))} />
              <Input label="右景压框" value={data.outer_landscape_right_overlap} type="number" onChange={(v) => set("outer_landscape_right_overlap", Number(v))} />
              <Input label="上景压框" value={data.outer_landscape_top_overlap} type="number" onChange={(v) => set("outer_landscape_top_overlap", Number(v))} />
            </div>
          )}
          <div className="mt-4 border-t border-[#E5E5EA] pt-3">
            <Checkbox label="内包套" checked={data.has_inner} onChange={(v) => set("has_inner", v)} />
          </div>
          {data.has_inner && (
            <div className="door-form-trim-grid gap-3 mt-3">
              <Input field="trim_back_in" label="内包套宽" required value={data.trim_back_in} type="number" onChange={(v) => set("trim_back_in", Number(v))} />
              <Input field="overlap_back_lr" label="左右压框" value={data.overlap_back_lr} type="number" onChange={(v) => set("overlap_back_lr", Number(v))} />
              <Input field="overlap_back_top" label="上压框" value={data.overlap_back_top} type="number" onChange={(v) => set("overlap_back_top", Number(v))} />
              <Combobox field="trim_style_inner" label="内包套款式" required value={data.trim_style_inner} options={["", ...o("TRIM_STYLES", TRIM_STYLES)]} onChange={(v) => set("trim_style_inner", v)} />
            </div>
          )}
          <div className="mt-3 rounded-lg border border-[#E5E5EA] bg-[#FAFAFC] p-3 text-[13px] text-[#3A3A3C] space-y-1.5">
            <div>门框规格：{frameWidth || 0} x {frameHeight || 0} = {frameArea.toFixed(3)} m2</div>
            <div>外围规格：{outerWidth || 0} x {outerHeight || 0} = {outerArea.toFixed(3)} m2</div>
            {hasFrontOuter && <div>外包套面积：{frontTrimArea.toFixed(3)} m2</div>}
            {hasInnerTrim && <div>内包套面积：{backTrimArea.toFixed(3)} m2</div>}
          </div>
        </Card>

        <Card title="车间生产批注">
          <div className="mb-3 border-l-2 border-[#007AFF] pl-3 text-sm" aria-label="自动生产批注">
            {automaticWorkshopNotes(data).map(note => <div key={note} className="break-words">{note}</div>)}
          </div>
          {trimRecommendationWarnings(data).map(warning => <p key={warning} role="status" className="mb-2 text-sm text-[#996000]">{warning}</p>)}
          <textarea
            value={data.sm}
            onChange={(e) => set("sm", e.target.value)}
            placeholder="补充图纸外的额外加工要求..."
            rows={3}
            className="w-full px-3 py-2 text-sm rounded-md bg-[#FAFAFC] border border-[#C7C7CC] outline-none transition-all duration-200 focus:border-[#007AFF] focus:bg-white focus:shadow-[0_0_0_3px_rgba(0,122,255,0.15)] resize-none"
          />
        </Card>

        <Card title="遮挡关系">
          <Checkbox
            label="启用门板、门框、门套/门头门柱遮挡"
            checked={Boolean(data.enable_occlusion)}
            onChange={(value) => set("enable_occlusion", value)}
          />
          <p className="mt-2 text-xs text-[#8E8E93]">
            仅影响打印与预览显示；原始门板、门框和门套实体仍完整保留。
          </p>
        </Card>

        {children}
      </div>}
      <LubanRulerModal
        open={lubanOpen}
        width={calculatedLightWidth}
        height={calculatedLightHeight}
        kind={lubanKind}
        onKindChange={setLubanKind}
        onClose={() => setLubanOpen(false)}
      />
    </div>
  );
});

export default DoorForm;
