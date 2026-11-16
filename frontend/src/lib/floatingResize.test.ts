import test from "node:test";
import assert from "node:assert/strict";
import { rightAnchoredPosition, resizeFloatingCorner } from "./floatingPreview.ts";
test("default window stays right aligned across viewport zoom/resize", () => {
  for (const width of [800, 1600, 2400]) assert.equal(rightAnchoredPosition(80, {width:510,height:600}, {width,height:1000}).x, width-526);
});
test("all four corners resize around their opposite corner and stay bounded", () => {
  for (const corner of ["nw", "ne", "sw", "se"] as const) {
    const start = {x:300,y:200}, size = {width:500,height:500};
    const result = resizeFloatingCorner(start,size,corner,corner.includes("w")?-60:60,corner.includes("n")?-60:60,{width:1200,height:1000});
    assert.equal(result.size.width,560); assert.equal(result.size.height,560);
    assert.equal(result.position.x+(corner.includes("w")?result.size.width:0),start.x+(corner.includes("w")?size.width:0));
    assert.equal(result.position.y+(corner.includes("n")?result.size.height:0),start.y+(corner.includes("n")?size.height:0));
    const huge = resizeFloatingCorner(start,size,corner,corner.includes("w")?-5000:5000,corner.includes("n")?-5000:5000,{width:1200,height:1000});
    assert.ok(huge.position.x>=8 && huge.position.y>=8);
    assert.ok(huge.position.x+huge.size.width<=1192 && huge.position.y+huge.size.height<=992);
  }
});
