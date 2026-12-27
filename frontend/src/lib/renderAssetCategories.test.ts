import assert from "node:assert/strict";
import test from "node:test";
import { CHAT_CATEGORIES, RENDER_CATEGORIES, chatReference, chatReferenceUse, drawingDesign, renderCategoryLabel, renderCategoryRole } from "./renderAssetCategories.ts";
import { clipboardImageFiles, isClipboardTextTarget } from "./clipboardImages.ts";

test("reference categories have the exact approved labels and order", () => {
  assert.deepEqual(RENDER_CATEGORIES, ["门扇款式", "拉手", "合页", "颜色", "门套款式", "花件"]);
});

test("category roles are automatic, with an explicit color target", () => {
  assert.deepEqual(RENDER_CATEGORIES.map(value => renderCategoryRole(value)), ["panel", "hardware", "hardware", "panel", "trim", "hardware"]);
  assert.equal(renderCategoryRole("颜色", "trim"), "trim");
  assert.equal(renderCategoryRole("拉手", "panel"), "hardware");
});

test("historical categories keep compatible labels and roles", () => {
  assert.equal(renderCategoryLabel("包套"), "门套款式");
  assert.equal(renderCategoryLabel("门扇"), "门扇款式");
  assert.equal(renderCategoryRole("门头"), "trim");
  assert.equal(renderCategoryRole("纹理", "frame"), "frame");
  assert.equal(renderCategoryRole("玻璃"), "glass");
});

test("chat swatches default to all metal faces without reclassifying ordinary door photos", ()=>{
  assert.ok(CHAT_CATEGORIES.includes("纹理"));
  assert.equal(chatReferenceUse("纹理","T-123"),"door-texture");
  assert.equal(chatReferenceUse("颜色","乱纹纹理"),"door-texture");
  assert.equal(chatReferenceUse("","竖拉丝纹理.png"),"door-texture");
  assert.equal(chatReferenceUse("颜色","铜门2号"),"door-color");
  assert.equal(chatReferenceUse("","3号色.png"),"door-color");
  assert.equal(chatReferenceUse("门扇款式","A001"),"component");
  assert.equal(chatReferenceUse("门扇款式","3号色单门"),"component");
  assert.equal(chatReferenceUse("拉手","乱纹铜拉手"),"component");
  assert.equal(chatReferenceUse("","image.png"),"component");
});

test("clipboard images are not duplicated between files and items", () => {
  const file = new File(["image"], "screen.png", { type: "image/png" });
  const data = { files: [file], items: [{ kind: "file", type: file.type, getAsFile: () => file }] };
  assert.deepEqual(clipboardImageFiles(data as unknown as DataTransfer), [file]);
  assert.deepEqual(clipboardImageFiles({ ...data, files: [] } as unknown as DataTransfer), [file]);
});

test("text and unrelated clipboard files do not become uploads", () => {
  const file = new File(["hello"], "text.txt", { type: "text/plain" });
  assert.deepEqual(clipboardImageFiles({ files: [file], items: [] } as unknown as DataTransfer), []);
  assert.equal(isClipboardTextTarget(null), false);
  assert.equal(isClipboardTextTarget({ closest: () => ({}) } as unknown as EventTarget), true);
  assert.equal(isClipboardTextTarget({ closest: () => null } as unknown as EventTarget), false);
});

test("ornament uploads distinguish finished panels and real hardware from detail samples",()=>{
  assert.deepEqual(chatReference("","IMG_2345.jpg"),{role:"panel",use:"auto"});
  assert.deepEqual(chatReference("","定位线稿.png"),{role:"panel",use:"locator"});
  assert.deepEqual(chatReference("门扇款式","盘龙门板"),{role:"panel",use:"component"});
  assert.deepEqual(chatReference("","圆形拉手.png"),{role:"hardware",use:"component"});
  assert.deepEqual(chatReference("","盘龙.png"),{role:"panel",use:"disc"});
  assert.deepEqual(chatReference("花件","门套花枝"),{role:"trim",use:"ornament"});
  assert.deepEqual(chatReference("","门框造型线.jpg"),{role:"frame",use:"molding"});
  assert.deepEqual(chatReference("玻璃","雕花"),{role:"glass",use:"component"});
  assert.deepEqual(chatReference("","玻璃花枝.png"),{role:"glass",use:"ornament"});
});

test("disc sizes inherit the correct CAD face and leaf",()=>{
  const params = {door_type:"子母门",dw:1450,dh:2150,door_panel_style:"圆盘造型",panel_disc_radius:215,
    panel_disc_center_height:1150,back_panel_same_as_front:false,back_door_panel_style:"大板布局",
    child_door_panel_style:"圆盘造型",child_panel_disc_radius:120,child_back_same_as_front:true};
  assert.match(drawingDesign(params,"front"),/门框宽高1450×2150mm.*直径430mm，圆心高度1150mm.*小扇.*直径240mm，圆心依线稿/);
  const back = drawingDesign(params,"back");
  assert.match(back,/背面.*主扇大板布局.*小扇.*直径240mm/);
  assert.doesNotMatch(back,/430|1150/);
});
