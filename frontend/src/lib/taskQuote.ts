import type { DoorFormData } from "./types";
import type { Accessory, QuoteItem, QuotePricingMode, QuoteTrimMetrics } from "./quoteTypes";
import { createEmptyQuoteItem, normalizeOpenDirection } from "./quoteTypes";
import { calculateDoorAreas } from "./doorAreas";
import { DEFAULT_EXTRA_TRIM_FACTOR, outerQuoteBasis } from "./quoteOuterPricing";

export function num(value: unknown): number {
  const parsed = Number(value || 0);
  return Number.isFinite(parsed) ? parsed : 0;
}

function rowFromAccessory(accessory: Accessory, productName = accessory.name, width: number | null = null, height: number | null = null, openDirection = ""): QuoteItem {
  return {
    accessoryId: accessory.id,
    category: accessory.category || "",
    productName,
    width,
    height,
    quantity: null,
    openDirection,
    unit: accessory.unit || "",
    unitPrice: accessory.unitPrice ?? 0,
  };
}

function findPriceItem(accessories: Accessory[], category: string, name?: string): Accessory | null {
  const query = String(name || "").trim();
  if (!query) return null;
  const scoped = accessories.filter((item) => item.category === category);
  return (
    scoped.find((item) => item.name.trim() === query) ||
    scoped.find((item) => item.name.includes(query) || query.includes(item.name.trim())) ||
    null
  );
}

function findStyleCombo(accessories: Accessory[], frontStyle: string, backStyle: string): Accessory | null {
  const front = frontStyle.trim();
  const back = backStyle.trim();
  if (!front || !back) return null;
  const scoped = accessories.filter((item) => item.category === "款式组合");
  return (
    scoped.find((item) => item.frontStyle === front && item.backStyle === back) ||
    scoped.find((item) => item.name.includes(front) && item.name.includes(back)) ||
    null
  );
}

function findHingePrice(accessories: Accessory[], hinge: string, doorType: string): Accessory | null {
  const query = hinge.trim();
  if (!query) return null;
  const matches = accessories.filter((item) => item.category === "合页" && (item.name.includes(query) || item.keywords?.includes(query)));
  if (!matches.length) return null;
  const needsDouble = ["对开门", "两定两开", "四开门", "折叠四开门"].some((name) => doorType.includes(name));
  return matches.find((item) => item.name.includes(needsDouble ? "对开" : "单门")) || matches[0];
}

function buildHingeQuoteRow(accessories: Accessory[], hinge: string, doorType: string, direction: string): QuoteItem | null {
  const query = hinge.trim();
  if (!query) return null;
  const needsDouble = ["对开门", "子母门", "两定两开", "四开门", "折叠四开门"].some((name) => doorType.includes(name));
  if (query.includes("暗合页")) {
    return {
      ...createEmptyQuoteItem(),
      productName: `暗合页（${needsDouble ? 6 : 3}只）`,
      openDirection: direction,
      unit: "套",
      unitPrice: needsDouble ? 1000 : 500,
    };
  }
  const hingeItem = findHingePrice(accessories, query, doorType);
  return hingeItem && num(hingeItem.unitPrice) > 0 ? rowFromAccessory(hingeItem, hingeItem.name, null, null, direction) : null;
}

export function buildQuoteRowsFromTask(
  params: DoorFormData,
  accessories: Accessory[],
  pricingMode: QuotePricingMode,
  trimUnitPrice: number,
  trimMetrics: QuoteTrimMetrics | null = null,
  extraTrimFactor = DEFAULT_EXTRA_TRIM_FACTOR,
): QuoteItem[] {
  const direction = normalizeOpenDirection(`${params.sel_kx || ""}${params.sel_nk || ""}`);
  const areas = calculateDoorAreas(params);
  const { frameWidth, frameHeight, outerWidth, outerHeight } = areas;
  const outerBasis = pricingMode === "outerArea" ? outerQuoteBasis(areas, trimMetrics) : null;
  const productDisplay = [params.material, params.product_name || params.zzcl].filter(Boolean).join("的");
  const material = findPriceItem(accessories, "制作材料", params.material || params.zzcl || productDisplay);
  const style = findStyleCombo(accessories, params.zmks || "", params.fmks || "");
  const lock = findPriceItem(accessories, "锁体", params.st_val);
  const packing = findPriceItem(accessories, "包装", params.sel_bz);
  const mainUnitPrice = num(style?.unitPrice) + num(material?.unitPrice) + num(lock?.unitPrice);

  const quoteWidth = outerBasis?.width ?? frameWidth;
  const quoteHeight = outerBasis?.height ?? frameHeight;
  // 起算面积和商品行尺寸必须来自同一报价模式。
  const rawDoorArea = quoteWidth && quoteHeight ? quoteWidth * quoteHeight * 0.000001 : 0;
  const effectiveDoorArea = rawDoorArea > 0 && rawDoorArea < 2 ? 2 : null;

  const rows: QuoteItem[] = [{
    accessoryId: style?.id ?? null,
    category: "门类组合",
    pricingRole: "mainDoor",
    productName: [params.door_type, productDisplay, params.zmks, params.fmks].filter(Boolean).join(" "),
    width: quoteWidth || null,
    height: quoteHeight || null,
    quantity: effectiveDoorArea,
    openDirection: direction,
    unit: "m2",
    unitPrice: mainUnitPrice,
  }];

  if (outerBasis?.extra && outerBasis.extra.netArea > 0) {
    rows.push({ ...createEmptyQuoteItem(), pricingRole: "extraTrim", category: "附加门套",
      productName: outerBasis.extra.side === "inner" ? "内门套（另计）" : "外门套（另计）",
      quantity: outerBasis.extra.netArea, unit: "m2",
      unitPrice: Number((mainUnitPrice * extraTrimFactor).toFixed(2)) });
  }

  if (pricingMode === "framePlusTrim") {
    ([
      ["外包套", trimMetrics?.outer.quoteArea || 0],
      ["内包套", trimMetrics?.inner.quoteArea || 0],
    ] as const).filter(([, area]) => area > 0).forEach(([productName, area]) => {
      rows.push({
        ...createEmptyQuoteItem(),
        productName,
        quantity: Number(area.toFixed(4)),
        unit: "m2",
        pricingRole: "frameTrim",
        unitPrice: trimUnitPrice,
      });
    });
  }

  const packingRow = packing && num(packing.unitPrice) > 0
    ? rowFromAccessory(packing, `包装-${packing.name}`, outerWidth || null, outerHeight || null)
    : null;

  const hingeRow = buildHingeQuoteRow(accessories, params.sel_hys || "", params.door_type || "", "");
  if (hingeRow) rows.push(hingeRow);

  const fingerprint = findPriceItem(accessories, "配件", params.fingerprint_lock);
  if (fingerprint && params.fingerprint_lock && params.fingerprint_lock !== "无") rows.push(rowFromAccessory(fingerprint));

  const handleNames = Array.from(new Set([params.zmls, params.fmls].filter((name) => name && name !== "标配拉手")));
  handleNames.forEach((handleName) => {
    const match = findPriceItem(accessories, "配件", handleName);
    if (match) rows.push(rowFromAccessory(match));
  });

  if ((params.qc_shape || "").includes("弧") || (params.sel_qc || "").includes("弧")) {
    const arcWindow = findPriceItem(accessories, "配件", "圆弧气窗");
    if (arcWindow) rows.push(rowFromAccessory(arcWindow));
  }

  if (packingRow) {
    rows.push(packingRow);
  }

  return rows;
}
