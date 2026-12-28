// Run the same pricing code as the browser. The model never supplies areas or totals.
const { readFileSync } = require("node:fs");
const { buildQuoteRowsFromTask } = require("./dist/taskQuote.js");
const { linkExtraTrimPrices, DEFAULT_EXTRA_TRIM_FACTOR } = require("./dist/quoteOuterPricing.js");
const {
  quoteItemQuantityText, quoteItemAmountText, quoteGroupUnitTotal, quoteGroupTotal,
  DEFAULT_QUOTE_NOTICE_TEXT,
} = require("./dist/quoteTypes.js");

const { form, accessories, metrics, price, savedGroup, edited, basis, before, billableItems } = JSON.parse(readFileSync(0, "utf8"));
if (savedGroup) {
  const total = quoteGroupTotal(savedGroup);
  if (!Number.isSafeInteger(total) || total <= 0) throw Error("Invalid saved quote total");
  process.stdout.write(JSON.stringify({ total }));
  return;
}
let group = edited;
if (!edited || basis) {
  const count = /^(\d+)\s*樘?$/.exec(String(form.sl).trim());
  const rows = buildQuoteRowsFromTask(form, accessories, basis || "outerArea", edited?.trimUnitPrice || 0, metrics);
  const main = rows.find(row => row.pricingRole === "mainDoor");
  main.unitPrice = price;
  if (edited) {
    if (basis === "framePlusTrim" && !rows.some(r=>r.pricingRole === "frameTrim")) throw Error("No trim to bill");
    // Rebuild only the geometry-based rows. Do not re-add deleted or reprice edited accessories.
    edited.items = [...rows.filter(r=>r.pricingRole), ...edited.items.filter(r=>!r.pricingRole)];
  } else {
    group = { doorQuantity: Number(count?.[1]), groupName: "第1组门", pricingMode: "outerArea",
      extraTrimFactor: DEFAULT_EXTRA_TRIM_FACTOR, items: rows };
  }
  group.items = linkExtraTrimPrices(group.items, group.extraTrimFactor);
} else if (group.pricingMode === "outerArea") {
  const extra = group.items.find(r=>r.pricingRole === "extraTrim");
  const oldExtra = before.items.find(r=>r.pricingRole === "extraTrim");
  if (extra && oldExtra && extra.unitPrice !== oldExtra.unitPrice) {
    group.extraTrimFactor = extra.unitPrice / price;
  } else if (price !== before.items.find(r=>r.pricingRole === "mainDoor").unitPrice) {
    group.items = linkExtraTrimPrices(group.items, group.extraTrimFactor);
  }
}
if (billableItems) {
  // Keep the ERP-calculated door geometry (including any reviewed overrides), not auto-priced extras.
  group.items = [group.items.find(row => row.pricingRole === "mainDoor"), ...billableItems];
}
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
