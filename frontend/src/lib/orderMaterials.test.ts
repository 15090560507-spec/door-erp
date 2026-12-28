import test from "node:test";
import assert from "node:assert/strict";
import { matchOrderMaterials } from "./orderMaterials.ts";

function asset(category: string, name: string, tags: string[] = []) {
  return {id:category+":"+name, category, name, tags};
}

test("a color code is a complete identifier and must be a color", () => {
  const catalog = ["2", "5", "12.5号色", "J2.5号色", "２．５.png"].map(name=>asset("颜色", name));
  catalog.push(asset("门扇款式","2.5"),asset("颜色","2号+2.5号色"));
  const [found] = matchOrderMaterials(catalog,{ys:"2.5号色"},"front");
  assert.deepEqual(found.ids, ["颜色:２．５.png"]);
  assert.equal(found.use,"door-color");
  assert.equal(found.role,"panel");
  for (const value of ["2.3号色","2.5/5号色","2.5号色+2号色"]) {
    assert.deepEqual(matchOrderMaterials(catalog,{ys:value},"front")[0].ids, []);
  }
});

test("compound finishes use separate swatch and texture files, including legacy textures", () => {
  const catalog = [asset("颜色","黄铜6#色"), asset("颜色","乱纹纹理"), asset("纹理","直丝")];
  for (const ys of ["6号色乱纹", "6号色（乱纹）","6号色 + 乱纹纹理"]) {
    const found = matchOrderMaterials(catalog, {ys}, "back");
    assert.deepEqual(found.map(m=>[m.use,m.ids]), [
      ["door-color",["颜色:黄铜6#色"]],["door-texture",["颜色:乱纹纹理"]],
    ]);
  }
  assert.deepEqual(matchOrderMaterials(catalog, {ys:"乱纹纹理"}, "front").map(m=>m.kind),["纹理"]);
  assert.deepEqual(matchOrderMaterials(catalog,{ys:"6号色乱纹",texture:"直丝"},"front")[1].ids,["纹理:直丝"]);
});

test("aliases, styles, trim, handle, lock and hinge are side-specific", () => {
  const catalog = [asset("款式","XZ-6032"),asset("门扇","平板"),asset("包套","02款门套"),
    asset("门套款式","03款门套"),asset("拉手","新标配拉手",["标配拉手"]),asset("拉手","长拉手"),
    asset("锁具","T5指纹锁"),asset("合页","明合页"),asset("门框","A款")];
  const order = {zmks:"xz 6032",fmks:"平板",has_outer:true,trim_style_outer:"02",has_inner:true,trim_style_inner:"03款",
    zmls:"标配",fmls:"长拉手",fingerprint_lock:"T5",sel_hys:"明合页",frame_style:"A款"};
  const front = matchOrderMaterials(catalog, order, "front");
  assert.deepEqual(front.flatMap(m=>m.ids),["款式:XZ-6032","门框:A款","包套:02款门套","拉手:新标配拉手","锁具:T5指纹锁","合页:明合页"]);
  assert.deepEqual(front.map(m=>m.role),["panel","frame","trim","hardware","hardware","hardware"]);
  const back = matchOrderMaterials(catalog, order, "back");
  assert.deepEqual(back.flatMap(m=>m.ids),["门扇:平板","门框:A款","门套款式:03款门套","拉手:长拉手","合页:明合页"]);
  assert.deepEqual(matchOrderMaterials(catalog, {has_outer:false,trim_style_outer:"02",fingerprint_lock:"无",zmls:"/"},"front"),[]);
});

test("aliases with multiple matches must remain ambiguous; do not guess by a substring", () => {
  const catalog = [asset("颜色","2.5"), asset("颜色","色板乙",["2.5号色"]),asset("锁具","T51指纹锁")];
  const [color,lock] = matchOrderMaterials(catalog,{ys:"2.5号色",fingerprint_lock:"T5"},"front");
  assert.deepEqual(color.ids,["颜色:2.5","颜色:色板乙"]);
  assert.deepEqual(lock.ids,[]);
});
