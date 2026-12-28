// Also compiled for the Weixin backend. Keep this module independent of the UI and HTTP client.
type Material = {id: string; name: string; category: string; tags?: string[]};
type Order = Partial<Record<"ys" | "zmks" | "fmks" | "zmls" | "fmls" | "fingerprint_lock" | "sel_hys" |
  "has_outer" | "has_inner" | "trim_style_outer" | "trim_style_inner" | "texture" | "frame_style", unknown>>;

const slots = {
  颜色: ["panel", "door-color"], 纹理: ["panel", "door-texture"], 门扇款式: ["panel","component"],
  门框: ["frame","component"], 门套款式: ["trim","component"], 拉手: ["hardware","component"],
  锁具: ["hardware","component"], 合页: ["hardware","component"],
} as const;
type Kind = keyof typeof slots;

function normalize(value: string) {
  return value.normalize("NFKC").trim().toLowerCase().replace(/\.(png|jpe?g|webp)$/,"").replace(/[\s_-]/g,"");
}

function categoryOf(asset: Material): string {
  const category = asset.category;
  if (["门扇", "款式"].includes(category)) return "门扇款式";
  if (["包套", "门套"].includes(category)) return "门套款式";
  if (["颜色", "其他"].includes(category)) {
    if (/纹理|乱纹|拉丝纹|纹路|texture/i.test(asset.name)) return "纹理";
    if (/色卡|色板|色样|号色|色块/.test(asset.name)) return "颜色";
  }
  return category;
}

// A number is an identifier, not a substring. Never treat 2, 2.5, 5, 12.5 or J2.5 as interchangeable.
function key(kind: Kind, value: string) {
  const s = normalize(value);
  switch (kind) {
    case "颜色": return s.replace(/^(?:色板|色号|色卡|颜色)[:：]?/, "").replace(/(?:号色?|#色?|色板|色卡|色)$/, "");
    case "纹理": return s.replace(/(?:纹理|纹路)$/, "");
    case "门套款式": return s.replace(/^(?:外包套|内包套|包套|门套)/, "").replace(/(?:款?(?:包套|门套)|款)$/, "");
    case "门扇款式": return s.replace(/(?:款式|门扇|门板)$/, "");
    case "拉手": return s.replace(/(?:拉手|把手)$/, "");
    case "锁具": return s.replace(/(?:指纹锁|智能锁|锁具)$/, "");
    case "合页": return s.replace(/(?:合页|铰链)$/, "");
    case "门框": return s.replace(/门框$/, "");
  }
}

export function matchOrderMaterials(catalog: Material[], p: Order, side: "front"|"back") {
  const back = side === "back";
  const wants: [Kind, string][] = [];
  function want(kind: Kind, raw: unknown) {
    const value = String(raw ?? "").trim();
    if (value && !/^(?:无|无锁|无指纹锁|不配|不装|没有|无拉手|无合页|无造型|\/|-|同正面)$/.test(value)) {
      wants.push([kind,value]);
    }
  }
  const finish = String(p.ys ?? "").normalize("NFKC").trim();
  const textures = /(?:乱纹|直丝|横丝|竖丝|拉丝纹|拉丝(?!铜)|锤纹|发丝纹)(?:纹理|纹路)?/g;
  const texture = finish.match(textures);
  // Keep separators between numbers: a two-tone spec like 2+5 must never turn into color 25.
  const color = texture ? finish.replace(textures, " ").replace(/^[\s(),、+\/]+|[\s(),、+\/]+$/g, "") : finish;
  want("颜色",color);
  want("纹理",p.texture || (texture ? [...new Set(texture)].join("+") : ""));
  want("门扇款式", back && p.fmks !== "同正面" ? p.fmks : p.zmks);
  want("门框",p.frame_style);
  if (back ? p.has_inner : p.has_outer) want("门套款式",back ? p.trim_style_inner : p.trim_style_outer);
  want("拉手",back && p.fmls !== "同正面" ? p.fmls : p.zmls);
  if (!back) want("锁具",p.fingerprint_lock);
  want("合页",p.sel_hys);
  return wants.map(([kind,value]) => {
    const [role,use] = slots[kind];
    const expected = key(kind, value);
    const eligible = catalog.filter(a=>categoryOf(a)===kind);
    const candidates = eligible.filter(a=>[a.name, ...(a.tags || [])].some(label=>
      normalize(label)===normalize(value) || (!!expected && key(kind,label)===expected)));
    // Prefer a complete color name (e.g. 黄铜6号) over a number extracted from a longer name.
    if (!candidates.length && kind==="颜色" && /^\d+(?:\.\d+)?$/.test(expected)) {
      for (const asset of eligible) {
        const code = normalize(asset.name).match(/^[\u4e00-\u9fff]+(\d+(?:\.\d+)?)(?:号色?|#色?)$/);
        if (code?.[1]===expected) candidates.push(asset);
      }
    }
    return {kind,role,use,value,ids:candidates.map(a=>a.id)};
  });
}
