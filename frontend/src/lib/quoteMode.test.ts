import assert from "node:assert/strict";
import test from "node:test";
import type { QuoteDoorGroup, QuoteItem } from "./quoteTypes";
import { changeTrimPrice, switchQuoteBasis } from "./quoteMode.ts";

const main: QuoteItem = { productName: "主门", category: "门类组合", unit: "m2", accessoryId: null,
  width: 900, height: 2100, quantity: 2, openDirection: "右开", unitPrice: 1588 };
const trim: QuoteItem = { ...main, category: "", productName: "内包套", width: null, height: null,
  quantity: 0.5, unitPrice: 600 };
const group: QuoteDoorGroup = { taskId: "demo", pricingMode: "framePlusTrim", trimUnitPrice: 600,
  groupName: "门", items: [main, trim, { ...trim, unitPrice: 450 }] };

test("旧版单只更新紧邻组合门的标准门套，保留自定义价格", () => {
  const rows = changeTrimPrice(group, 700);
  assert.deepEqual(rows.map(row => row.unitPrice), [1588, 700, 450]);
  assert.equal(group.items[1].unitPrice, 600);
});
test("切换计价只更换面积依据，保留主门单价、排序和同名手工项", () => {
  const tagged = changeTrimPrice(group, 720);
  const manual = { ...trim, unitPrice: 720 };
  const updated = switchQuoteBasis({ ...group, items: [manual, ...tagged] }, [
    { ...main, pricingRole: "mainDoor", width: 1200, quantity: null, unitPrice: 0 },
    { ...trim, pricingRole: "extraTrim" },
  ]);
  assert.equal(updated[0], manual);
  assert.equal(updated[1].width, 1200);
  assert.equal(updated[1].unitPrice, 1588);
  assert.equal(updated[2].pricingRole, "extraTrim");
  assert.equal(updated[3].unitPrice, 450);
});
