import test from "node:test";
import assert from "node:assert/strict";
import { renderIntent, renderOptions } from "./renderIntent.ts";

test("questions stay text even after a render", ()=>{
  for (const text of ["250+652等于多少呢", "再加 100", "你是谁", "不要生图", "生成效果图多少钱？",
    "帮我写一个生成铜门效果图的提示词", "怎么渲染", "帮我把这句话改成英文", "Can you generate an image?",
    "帮我把250换成美元", "这个怎么算", "把这段话改为白话文", "生图失败了", "不是要生图",
    "我也想模型不只是生图，也能回答等问题"]) {
    assert.equal(renderIntent(text,true),"text",text);
    assert.equal(renderIntent(text,false),"text",text);
  }
});

test("look at images only with a picture available; no image generation for visual questions", ()=>{
  for (const text of ["这张图是什么颜色", "看看拉手搭不搭", "换成3号色好看吗", "这款门适合什么颜色？",
    "不要生图，只分析一下图一和图二的区别", "这张图怎么改成深铜色？"]) {
    assert.equal(renderIntent(text,true),"vision",text);
    assert.equal(renderIntent(text,false),"text",text);
  }
});

test("explicit renders and short revisions still generate", ()=>{
  assert.equal(renderIntent("圆内用图二的盘龙，花枝按图三",true),"render");
  assert.equal(renderIntent("门板参考图能补上盘龙吗？",true),"vision");
  assert.notEqual(renderIntent("圆内用图二的盘龙，先不要生成",true),"render");
  for (const text of ["按图一的门体结构，参考图二颜色，生成铜门效果图","颜色加深","拉手换成3号色",
    "2.5号色，铜拉手，@XZ-802", "再来一版", "请把背景换成白色", "铜色深一点"]) {
    assert.equal(renderIntent(text,true),"render",text);
  }
});

test("chat output settings apply only to the requested turn", ()=>{
  for (const text of ["生成2张不同风格的2k效果图！", "来两张 2K", "２Ｋ，２张", "渲染两版不同风格的 2 K 效果图",
    "出2张2k", "给我两张不同风格的2K效果图", "生成效果图 2 张，2K", "生成两张2K效果图，一张现代、一张中式"]) {
    assert.equal(renderIntent(text, true), "render", text);
    assert.deepEqual(renderOptions(text), {size:"2k", count:2, error:""}, text);
  }
  assert.deepEqual(renderOptions("生成4K效果图"), {size:"4k", count:1, error:""});
  for (const text of ["换成3号色", "按这两张图生成效果图", "参考第2张，重新渲染", "图2的颜色，生成一张",
    "两张参考图，生成效果图", "不要2张，只要一张", "按图2的 2.5号色，来一张", "两张图合成效果图", "@4K色板 生成效果图", ""]) {
    assert.deepEqual(renderOptions(text), {size:"1k", count:1, error:""}, text);
  }
  assert.match(renderOptions("生成三张效果图").error, /张数/);
  assert.match(renderOptions("生成8K效果图").error, /清晰度/);
  for (const text of ["生成2张2K效果图多少钱？", "比较这两张2k图", "不要生成2张效果图", "两张效果图有什么区别"]) {
    assert.notEqual(renderIntent(text, true), "render", text);
  }
});
