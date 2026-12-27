// Run the same pricing code as the browser. The model never supplies areas or totals.
const { readFileSync } = require("node:fs");
const { buildQuoteRowsFromTask } = require("./dist/taskQuote.js");
const { linkExtraTrimPrices, DEFAULT_EXTRA_TRIM_FACTOR } = require("./dist/quoteOuterPricing.js");
const {
  quoteItemQuantityText, quoteItemAmountText, quoteGroupUnitTotal, quoteGroupTotal,
  DEFAULT_QUOTE_NOTICE_TEXT,
} = require("./dist/quoteTypes.js");

const { form, accessories, metrics, price, savedGroup } = JSON.parse(readFileSync(0, "utf8"));
if (savedGroup) {
  const total = quoteGroupTotal(savedGroup);
  if (!Number.isSafeInteger(total) || total <= 0) throw Error("Invalid saved quote total");
  process.stdout.write(JSON.stringify({ total }));
  return;
}
const count = /^(\d+)\s*樘?$/.exec(String(form.sl).trim());
const rows = buildQuoteRowsFromTask(form, accessories, "outerArea", 0, metrics);
const main = rows.find(row => row.pricingRole === "mainDoor");
main.unitPrice = price;
const group = {
  doorQuantity: Number(count?.[1]), groupName: "第1组门", pricingMode: "outerArea",
  extraTrimFactor: DEFAULT_EXTRA_TRIM_FACTOR, items: linkExtraTrimPrices(rows, DEFAULT_EXTRA_TRIM_FACTOR),
};
const lines = group.items.map(item => {
  const qty = quoteItemQuantityText(item);
  const amount = quoteItemAmountText(item);
  if (!qty || !amount || !Number.isSafeInteger(Number(amount)) || Number(item.unitPrice) < 0) {
    throw Error("Invalid quote row");
  }
  return { qty, amount };
});
const total = quoteGroupTotal(group);
if (!Number.isSafeInteger(total) || total <= 0) throw Error("Invalid quote total");
process.stdout.write(JSON.stringify({
  group, lines, total, subtotal: quoteGroupUnitTotal(group), notice: DEFAULT_QUOTE_NOTICE_TEXT,
}));
