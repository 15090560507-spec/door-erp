import type { QuoteDoorGroup, QuoteItem } from "./quoteTypes";

// 旧版门框模式没有角色标记，只识别紧跟组合门的标准门套行。
function taggedRows(group: QuoteDoorGroup): QuoteItem[] {
  const rows = group.items;
  if (!group.taskId || rows.some(row => row.pricingRole) || rows[0]?.category !== "门类组合") return rows;
  const tagged: QuoteItem[] = [{ ...rows[0], pricingRole: "mainDoor" }, ...rows.slice(1)];
  if (group.pricingMode !== "framePlusTrim") return tagged;
  const names = new Set(["外包套", "内包套"]);
  for (let i = 1; i < tagged.length; i++) {
    const row = tagged[i];
    if (row.accessoryId || row.category || row.width || row.height || !row.quantity || row.unit !== "m2"
      || row.unitPrice !== group.trimUnitPrice || !names.delete(row.productName)) break;
    tagged[i] = { ...row, pricingRole: "frameTrim" };
  }
  return tagged;
}

export function changeTrimPrice(group: QuoteDoorGroup, unitPrice: number) {
  return taggedRows(group).map(row => row.pricingRole === "frameTrim" ? { ...row, unitPrice } : row);
}

export function switchQuoteBasis(group: QuoteDoorGroup, generated: QuoteItem[]) {
  const rows = taggedRows(group);
  const main = rows.find(row => row.pricingRole === "mainDoor");
  const basis = generated.filter(row => row.pricingRole).map(row =>
    row.pricingRole === "mainDoor" && main
      ? { ...main, width: row.width, height: row.height, quantity: row.quantity }
      : row);
  if (!main) return [...basis, ...rows.filter(row => !row.pricingRole)];
  return rows.flatMap(row => row === main ? basis : row.pricingRole ? [] : [row]);
}
