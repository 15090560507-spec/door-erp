export type RenderAction = "text" | "vision" | "render";

const writing = /文案|提示词|代码|邮件|这段话|这句话|只[用要]文字|纯文字|只回答|只聊天/;
const pricing = /费用|价格|多少钱|收费|计费|扣费|额度|余额|教程|用法/;
const question = /[?吗么呢]|如何|怎样|为何|多少|几[个张次种]|能否|能不能|可不可以|是不是|有没有|哪[个种张款里]|建议|推荐|请问|分析|评价|看[看下]|识别|对比|区别|合适不|好不好|如果|假如|是否|会不会|^(what|how|why|can|could|would)/;
const noRender = /(?:不(?:要|用|需(?:要)?)?|别|停止|取消|暂缓|禁止)(?:再|帮我|给我|继续)?(?:画|出图|生图|生成|渲染|改图|绘制|修改)|(?:不是|不只|除了|能不能|你能|你会|你可以).*(?:画|图|渲染)|失败|报错|超时|原因|问题|原理|功能|介绍/;
const create = /生图|出图|(?:^|请|帮我|重新|再次|继续|直接)渲染|(?:生成|绘制|画|制作|重做|渲染|来一张|再来|做一)[^。]{0,30}(?:图|铜门|大门|门扇|入户门)|重画|重绘|改图|再来一版|再来一张|^generate(an?)?image/;
const edit = /换成|替换为|换[个一下]|改成|改为|调[成深浅亮暗]|加深|减淡|加[宽高粗亮]|缩[小短]|放大|拉长|[深浅亮暗长短粗细高低]一?[点些]|去掉|移除|加上|增加/;
const design = /颜色|配色|铜门|门[扇板框锁套型体]|拉手|把手|花纹|纹理|材质|款式|五金|背景|合页|锁具|线稿|玻璃|花件|花枝|盘龙|圆盘|线条|色$/;
const visual = /这[款张扇幅]|[图门]上|图[中里一二三四五1-9]|图片|这图|效果图|底图|上[一张幅版]|搭配|看[看下图]|识别|好看|你觉得怎么样|你看怎么样|image|photo/;

const quantity = /(\d+|[零一二两三四五六七八九十]+)(张|幅|版|款|种)/g;
const resolution = /(?<![a-z\d.])(\d+(?:\.\d+)?)\s*k(?![a-z\d])/g;
const outputVerb = /(?:生成|绘制|渲染|重做|出图|生图|输出|制作|做|出|画|来|给我|只要|需要|数量[:为]?)(?:效果图|一共|共|个|的)?$/;
const shortRequest = /^(?:请|帮我|给我)?(?:再来|来|做|生成|出|渲染|画|输出)?[,、]?(?:\d+|[一二两三四])(?:张|幅|版|款|种)(?:不同风格|不同款式)?(?:的?效果图)?[,、!。]*$/;

// Read only this turn's output instructions. An input such as “参考第二张”
// or “按这两张图” must never increase the number of paid outputs.
export function renderOptions(message: string) {
  const text = message.normalize("NFKC").toLowerCase().replace(/@[^@\s,。;]+/g, "");
  let size = "1k", count = 1;
  for (const match of text.matchAll(resolution)) {
    const before = text.slice(0, match.index).trimEnd();
    if (/(?:不要|不用|别用|不是|参考图|原图|素材|上传的)$/.test(before)) continue;
    size = match[1] + "k";
  }
  const plain = text.replace(resolution, "").replace(/\s+/g, "");
  let explicit = false;
  for (const match of plain.matchAll(quantity)) {
    const before = plain.slice(0, match.index);
    const after = plain.slice(match.index! + match[0].length);
    if (/^(?:参考|素材|底图|线稿|原图|色板|照片|图[片像]?的)/.test(after)) continue;
    if (/(?:不要|不用|不是|别|第|这|那|前|后|参考|上传|按照|根据|按|用)$/.test(before)) continue;
    // “生成两张，一张现代、一张中式” describes two outputs, not one.
    if (outputVerb.test(before)) explicit = true;
    else if (explicit || !/(?:^|[,。;!、])$/.test(before) || !/^(?:好|的|不同|效果图|风格|[,。;!、]|$)/.test(after)) continue;
    if (/[款种]/.test(match[2]) && !/^(?:不同|风格|方案|效果|版本|[,。;!、]|$)/.test(after)) continue;
    count = match[1] === "一" ? 1 : /^[二两]$/.test(match[1]) ? 2 : Number(match[1]);
  }
  const error = ![1, 2].includes(count) ? "一次可生成 1 或 2 张，请修改张数。" :
    !["1k", "2k", "4k"].includes(size) ? "清晰度支持 1K、2K 或 4K，请修改后发送。" : "";
  return {size, count, error};
}

// Auto mode only starts a paid render on a clear image request or design instruction.
// An existing canvas, an old prompt or a coincidental asset name is not an instruction.
export function renderIntent(message: string, hasPicture: boolean): RenderAction {
  const text = message.normalize("NFKC").toLowerCase().replace(/\s+/g, "");
  if (!text || writing.test(text) || pricing.test(text) ||
      /^(?:请|帮我)?(?:计算|算一下|算算|翻译|写一|解释一下)|^(?:can|could)yougenerate/.test(text)) return "text";
  if (!question.test(text) && !noRender.test(text)) {
    if (create.test(text)) return "render";
    if (hasPicture && shortRequest.test(text.replace(resolution, ""))) return "render";
    const revision = edit.test(text) && (design.test(text) || /铜色|^(?:再)?(?:加深|放大|缩小|[深浅亮暗长短粗细高低]一?[点些])/.test(text));
    const material = /(?:按|照).*(?:线稿|参考图|图[一二12])|号色|拉丝[铜纹]|[白黑灰]色背景/.test(text);
    const decoration = /(?:圆内|圆里|圆盘|定位圆|花枝|花件|造型线|线条|门板).{0,18}(?:做成|照着|按图|参考图|用图|补齐|补上|做盘龙|做浮雕)/.test(text);
    if (hasPicture && (revision || material || decoration)) return "render";
  }
  if (hasPicture && (visual.test(text) || design.test(text))) return "vision";
  return "text";
}
