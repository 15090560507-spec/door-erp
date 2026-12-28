const { readFileSync } = require("node:fs");
const { matchOrderMaterials } = require("./dist/orderMaterials.js");

const { assets, form, sides } = JSON.parse(readFileSync(0, "utf8"));
const matches = sides.map(side => [side, matchOrderMaterials(assets, form, side)]);
process.stdout.write(JSON.stringify(Object.fromEntries(matches)));
