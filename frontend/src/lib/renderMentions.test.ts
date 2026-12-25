import test from "node:test";
import assert from "node:assert/strict";
import { matchAssets, searchAssets } from "./renderMentions.ts";
import type { RenderAsset } from "./renderApi";

const catalog = ["2.5号色","5号色","XZ-802","拉手","铜拉手","铜拉手"].map((name,i) =>
  ({id:String(i), name, tags:i===2?["门型甲"]:[],category:"款式"} as RenderAsset));
test("recognizes full names and aliases without matching substrings of codes", () => {
  const matches = matchAssets(catalog,"2.5号色，xz 802，铜拉手");
  assert.deepEqual([...matches.keys()].sort(),["2.5号色","xz802","铜拉手"]);
  assert.equal(matches.get("铜拉手")?.length,2);
  assert.equal(matchAssets(catalog,"XZ-8023，不要铜拉手").size,0);
  assert.equal(matchAssets(catalog,"门型甲").get("门型甲")?.[0].name,"XZ-802");
  assert.equal(searchAssets(catalog,"XZ8").length,1);
});
