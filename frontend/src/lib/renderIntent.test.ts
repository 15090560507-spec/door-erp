import test from "node:test";
import assert from "node:assert/strict";
import { renderIntent } from "./renderIntent.ts";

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
  for (const text of ["按图一的门体结构，参考图二颜色，生成铜门效果图","颜色加深","拉手换成3号色",
    "2.5号色，铜拉手，@XZ-802", "再来一版", "请把背景换成白色", "铜色深一点"]) {
    assert.equal(renderIntent(text,true),"render",text);
  }
});
