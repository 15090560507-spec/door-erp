import { createHash } from "node:crypto";
import { readFile, realpath, stat } from "node:fs/promises";
import { homedir } from "node:os";
import { join, sep } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

const channel = "openclaw-weixin";
const maxSheetBytes = 10 * 1024 * 1024;
const url = "http://127.0.0.1:18089/api/door-intake/weixin/message";
const reply = text => ({ handled: true, reply: { text } });

const bindingGuide = "请先在 ERP 的微信草稿中生成绑定码并发送绑定指令。";
const menuLabels = ["西州 ERP", "图纸录入", "微信草稿", "效果渲染", "报价系统"];
const menuCommands = ["菜单", "你好", "您好", "ERP", "打开ERP", "网址"];

function validHome(home) {
  if (!/^https:\/\/[^/\s?#@\\]+\/(?:[^\s?#\\]*\/)?$/.test(home)) return false;
  try {
    return Boolean(new URL(home).hostname);
  } catch {
    return false;
  }
}

// Only isolate links from fixed ERP responses, never arbitrary URLs in customer or model text.
function webReplyParts(message, result) {
  if (message.paths.length || !result.includes("https://")) return;
  const command = message.text.toUpperCase().replace(/^[。！! ]+|[。！! ]+$/g, "");
  const lines = result.split("\n");
  const unbound = lines[0] === bindingGuide;
  const status = ["查询绑定", "绑定状态", "查看绑定"].includes(command) &&
    lines.length === 3 && lines[0].startsWith("已绑定 ERP 账号：") && /^近 30 天微信草稿：\d+ 份$/.test(lines[1]);
  if ((unbound && lines.length === 2) || status) {
    const link = lines.pop();
    if (!link.endsWith("?wx=drafts") || !validHome(link.slice(0, -"?wx=drafts".length))) return;
    return { guide: lines.join("\n"), links: [link], labels: ["微信草稿"] };
  }

  const bound = /^绑定\s*[0-9A-F]{12}$/.test(command) && lines[0].startsWith("已绑定 ERP 账号：") && lines[1] === "";
  if (!bound && !menuCommands.includes(command)) return;
  const prefix = lines.splice(0, bound ? 2 : unbound ? 1 : 0).join("\n").trim();
  const home = lines[1];
  if (!validHome(home)) return;
  const links = [home, ...["entry", "drafts", "render", "quote"].map(id => home + "?wx=" + id)];
  const labels = [...menuLabels];
  for (const [i, link] of links.entries()) {
    if (lines.shift() !== labels[i] || lines.shift() !== link) return;
  }
  if (prefix && lines.length) return;
  if (lines.at(-2) === "核对本单" && lines.at(-1).startsWith(home + "?wx=") &&
      /^[0-9a-f]{24}$/.test(lines.at(-1).slice(home.length + 4))) {
    links.push(lines.pop());
    labels.push(lines.pop());
  }
  const notes = lines.join("\n").trim();
  if (/https?:\/\//i.test(prefix + notes)) return;
  if (command === "网址" && !unbound) return { links: [home] };
  const order = "链接顺序：" + labels.map((name, i) => (i + 1) + ". " + name).join("、");
  return { guide: [prefix, order, notes].filter(Boolean).join("\n"), links, labels };
}

async function menuReply(api, message, result, signal) {
  const parts = webReplyParts(message, result);
  if (!parts) return reply(result);
  const { guide, links, labels } = parts;
  if (!guide) return reply(links[0]);
  // The hook returns one payload. Use the active account's own adapter for preceding bubbles.
  let sent = 0;
  try {
    const adapter = await api.runtime.channel.outbound.loadAdapter(channel);
    if (!adapter?.sendText) return reply(result);
    for (const text of [guide, ...links.slice(0, -1)]) {
      if (signal?.aborted) return { handled: true };
      const delivery = await adapter.sendText({
        cfg: api.config, accountId: message.accountId, to: message.from, text,
      });
      if (delivery?.messageId === "") return { handled: true };
      sent++;
    }
    return signal?.aborted ? { handled: true } : reply(links.at(-1));
  } catch {
    if (signal?.aborted) return { handled: true };
    // Keep the ordinary single-reply path on older hosts or interruption.
    if (!sent) return reply(result);
    return reply(links.slice(sent - 1).map((link, i) => labels[sent - 1 + i] + "\n" + link).join("\n"));
  }
}

async function imageUrl(file) {
  // Only the host's staged inbound media, never a filename in the message body.
  const root = await realpath(join(process.env.OPENCLAW_STATE_DIR || join(homedir(), ".openclaw"), "media", "inbound"));
  const path = await realpath(file);
  if (!path.startsWith(root + sep)) throw Error("outside inbox");
  const info = await stat(path);
  if (!info.isFile() || info.size > 8 * 1024 * 1024) throw Error("invalid size");
  const data = await readFile(path);
  let type;
  if (data.readUInt16BE(0) === 0xffd8) type = "jpeg";
  else if (data.readUInt32BE(0) === 0x89504e47) type = "png";
  else if (data.toString("ascii", 8, 12) === "WEBP") type = "webp";
  else throw Error("unsupported image");
  return "data:image/" + type + ";base64," + data.toString("base64");
}

async function send(message, signal) {
  const token = (await readFile(join(homedir(), ".config", "door-weixin", "token"), "utf8")).trim();
  if (token.length < 32) throw Error("not configured");
  const timeout = AbortSignal.timeout(119000);
  const response = await fetch(url, {
    method: "POST", redirect: "error", signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    headers: { "Content-Type": "application/json", Accept: "application/json, image/jpeg", Authorization: "Bearer " + token },
    body: JSON.stringify(message),
  });
  if (!response.ok) {
    if (message.delivery) {
      if ([401, 403, 404, 409].includes(response.status)) return { status: "stale" };
      throw Error("poll failed");
    }
    if ([400, 403, 409, 502, 503].includes(response.status)) {
      const result = await response.json();
      if (typeof result.detail === "string") return result.detail;
    }
    throw Error("request failed");
  }
  if (response.headers.get("content-type")?.split(";")[0] === "image/jpeg") {
    const size = Number(response.headers.get("content-length"));
    if (size > maxSheetBytes) return "图片过大，请在 ERP 中查看。";
    const jpeg = Buffer.from(await response.arrayBuffer());
    if (jpeg.length > maxSheetBytes || (size && jpeg.length !== size) ||
        jpeg.length < 4 || jpeg.readUInt16BE(0) !== 0xffd8 || jpeg.readUInt16BE(jpeg.length - 2) !== 0xffd9) {
      throw Error("invalid sheet");
    }
    const quoteId = response.headers.get("x-door-quote");
    if (!message.delivery && quoteId && /^\d+$/.test(quoteId)) return { sheet: jpeg, quoteId };
    const sync = response.headers.get("x-door-sync");
    if (!message.delivery && sync) {
      return { sheet: jpeg, sync, taskId: response.headers.get("x-door-task") || "" };
    }
    return jpeg;
  }
  const result = await response.json();
  if (message.delivery) {
    if (["pending", "stale"].includes(result.status)) return { status: result.status };
    if (result.status !== "failed") throw Error("invalid delivery response");
  }
  if (typeof result.reply !== "string" || !result.reply) throw Error("missing reply");
  if (message.auto_delivery && /^[a-f0-9]{32}$/.test(result.delivery)) return result;
  return result.reply;
}

async function saveSheet(api, jpeg) {
  // Only the host creates the outbound path; never accept a filename or URL from chat.
  const saved = await api.runtime.channel.media.saveMediaBuffer(
    jpeg, "image/jpeg", "outbound", maxSheetBytes, "order-sheet.jpg",
  );
  return saved.path;
}

const fallback = "这次没能自动发图。请发“查看效果图”取回结果，不用重新生成。";

async function followDelivery(api, adapter, target, poll, submit, wait) {
  // The inbound hook ends with the acknowledgement. Poll only the issued ticket,
  // never replay the confirmation or a command against a later draft.
  const deadline = Date.now() + 25 * 60_000;
  let failures = 0;
  while (Date.now() < deadline) {
    await wait(5000, undefined, { ref: false });
    let result;
    try {
      result = await submit(poll);
      failures = 0;
    } catch {
      if (++failures < 4) continue;
      break;
    }
    if (result?.status === "stale") return;
    if (result?.status === "pending") continue;
    if (typeof result === "string") return adapter.sendText({ ...target, text: result });
    if (!Buffer.isBuffer(result)) break;
    try {
      const mediaUrl = await saveSheet(api, result);
      await adapter.sendMedia({ ...target, mediaUrl, text: "" });
      return;
    } catch {
      break;
    }
  }
  await adapter.sendText({ ...target, text: fallback });
}

// The host may replace the original image placeholder with a media envelope.
// Paths in that envelope are never used to open files.
function imagePlaceholder(value) {
  return !value || /^(?:\[图片\]|\[image\]|<media:image>|\[media attached:[^\r\n]*\])(?:\s*(?:<media:image>|\[图片\]))?$/i.test(value);
}

function messageIndex(queue, event) {
  const body = (event.cleanedBody || "").trim();
  if (event.messageId != null) {
    const index = queue.findIndex(m => m.mid === String(event.messageId));
    if (index >= 0 && queue[index].paths.length) return index;
  }
  const media = queue.filter(m => m.paths.length && imagePlaceholder(m.text));
  if (imagePlaceholder(body) && media.length) {
    if (media.length === 1) return queue.indexOf(media[0]);
    const exact = media.filter(m => m.paths.some(path => path && body.includes(path)));
    return exact.length === 1 ? queue.indexOf(exact[0]) : -1;
  }
  const index = queue.findIndex(m => m.text && m.text === body);
  if (index >= 0) return index;
  // Older hosts may wrap the attachment in a multi-line transcript. Match
  // only the path of one queued inbound event, never a path taken from text.
  const attachments = body.split(/\r?\n/).filter(line => line.startsWith("[media attached:"));
  if (attachments.length === 1) {
    const exact = media.filter(m => m.paths.some(path => path && attachments[0].includes(path)));
    if (exact.length === 1) return queue.indexOf(exact[0]);
  }
  // Match complete bodies only, not a digit embedded in a dimension or timestamp.
  const matches = queue.filter(m => m.text && (body.endsWith("\n" + m.text) || body.endsWith("] " + m.text)));
  if (matches.length === 1) return queue.indexOf(matches[0]);
  if (media.length === 1 && /(?:\n|\] )(?:<media:image>|\[图片\]|\[media attached:[^\r\n]*\])$/i.test(body)) {
    return queue.indexOf(media[0]);
  }
  return -1;
}

function inboundMedia(event, mid) {
  const meta = event.metadata || {};
  const quoted = Boolean(event.replyToId || event.replyToIdFull || event.replyToIsQuote ||
    meta.replyToId || meta.replyToIdFull || meta.replyToIsQuote || meta.replyToBody);
  // The Weixin adapter appends quoted attachments after the user's own media.
  // Never treat a quoted order sheet as a new reference image.
  if (Array.isArray(event.media) && event.media.length) {
    const current = event.media.filter(item => item?.path && (!item.messageId || String(item.messageId) === mid)
      && !["reply", "quote", "quoted", "reply_to"].includes(item.source)
      && (!quoted || String(item.messageId) === mid || imagePlaceholder(event.content?.trim())));
    return { paths: current.map(m => m.path), types: current.map(m => m.contentType || m.kind), quoted };
  }
  if (quoted && !imagePlaceholder(event.content?.trim())) return { paths: [], types: [], quoted };
  return {
    paths: Array.isArray(meta.mediaPaths) && meta.mediaPaths.length ? meta.mediaPaths : (meta.mediaPath ? [meta.mediaPath] : []),
    types: Array.isArray(meta.mediaTypes) && meta.mediaTypes.length ? meta.mediaTypes : [meta.mediaType],
    quoted,
  };
}

export function registerBridge(api, submit = send, wait = sleep) {
  // cleanedBody may contain an envelope or quoted history. Only forward the
  // original message_received event for this account and direct conversation.
  const pending = new Map();
  const inflight = new Map();
  api.on("message_received", (event, ctx) => {
    const messageId = event.messageId ?? ctx.messageId ?? event.metadata?.messageId;
    if (ctx.channelId !== channel || !ctx.accountId || !event.from || !messageId) return;
    const key = ctx.sessionKey || event.sessionKey;
    const suffix = ":" + channel + ":" + ctx.accountId.toLowerCase() + ":direct:" + event.from.toLowerCase();
    if (!key?.endsWith(suffix)) return;
    const queue = pending.get(key) || [];
    const mid = String(messageId);
    if (queue.some(m => m.mid === mid)) return;
    if (pending.size >= 256 && !pending.has(key)) pending.delete(pending.keys().next().value);
    queue.push({
      received: Date.now(), mid, text: (event.content || "").trim(),
      from: event.from, accountId: ctx.accountId,
      peer: createHash("sha256").update(suffix).digest("hex"),
      ...inboundMedia(event, mid),
    });
    pending.set(key, queue.slice(-12));
  });

  // At dispatch time OpenClaw still supplies the original message id. The later
  // agent hook only receives a decorated prompt; it cannot reliably identify photos.
  api.on("before_dispatch", async (event, ctx) => {
    const key = ctx.sessionKey || event.sessionKey;
    const mid = event.messageId ?? ctx.messageId;
    if (ctx.channelId !== channel || !ctx.accountId || !key || !mid || event.isGroup) return;
    const queue = (pending.get(key) || []).filter(m => Date.now() - m.received < 180000);
    const index = queue.findIndex(m => m.mid === String(mid) && m.accountId === ctx.accountId);
    if (index < 0) return;
    const message = queue[index];
    if (!message.paths.length && !imagePlaceholder(message.text)) return;
    const result = await consume(key, queue, index, ctx);
    return { handled: true, text: result.reply?.text || "" };
  }, { timeoutMs: 130000 });

  api.on("before_agent_reply", async (event, ctx) => {
    const key = ctx.sessionKey;
    if (ctx.messageProvider !== channel && ctx.channel !== channel && !key?.includes(":" + channel + ":")) return;
    const queue = (pending.get(key) || []).filter(m => Date.now() - m.received < 180000);
    const index = messageIndex(queue, event);
    if (index < 0) return reply("没能核对这条微信消息，未改动订单。若发的是色板，请先发“按色板生成订单效果图”，再单独发图。");
    return consume(key, queue, index, ctx);
  }, { eligibleTriggers: ["user"], timeoutMs: 130000 });

  async function consume(key, queue, index, ctx) {
    const [message] = queue.splice(index, 1);
    if (queue.length) pending.set(key, queue);
    else pending.delete(key);
    // A short follow-up must not overtake an image while it is still being read from disk.
    const previous = inflight.get(key);
    const next = (async () => {
      if (previous) await previous.catch(() => {});
      if (ctx.hookInvocation?.signal?.aborted) return { handled: true };
      return forward(message, ctx);
    })();
    inflight.set(key, next);
    try {
      return await next;
    } finally {
      if (inflight.get(key) === next) inflight.delete(key);
    }
  }

  async function forward(message, ctx) {
    const { peer, mid, paths, types } = message;
    let text = message.text;
    if (text === "[语音]") return reply("这条语音没有转写文字，请在微信转成文字后发送。");
    if (imagePlaceholder(text)) text = "";
    if (["[文件]", "[视频]"].includes(text)) return reply("请发送文字或 JPG、PNG、WebP 截图。");
    const files = paths.filter((_, i) => types[i]?.startsWith("image") ||
      ((!types[i] || types[i] === "application/octet-stream") && !text));
    if (!text && !files.length) return reply("没有取得图片，请重新发送或用文字补充。");
    if (files.length > 3) return reply("每次最多发送 3 张图片。");
    let images;
    try {
      images = await Promise.all(files.map(imageUrl));
    } catch {
      return reply("未能读取图片，请重新发送 8 MB 以内的 JPG、PNG 或 WebP。");
    }
    const signal = ctx.hookInvocation?.signal;
    const target = { cfg: api.config, accountId: message.accountId, to: message.from };
    let adapter;
    let progress;
    let finished = false;
    try {
      const confirm = !images.length && /^[。！! ]*(确认|确认生成效果图|确认渲染)[。！! ]*$/.test(text);
      if (confirm) {
        try {
          adapter = await api.runtime?.channel?.outbound?.loadAdapter(channel);
        } catch { /* Older hosts use the synchronous response. */ }
      }
      const request = { peer, mid, text, images };
      if (message.quoted) request.quoted = true;
      if (confirm && adapter?.sendMedia && adapter?.sendText && api.runtime.channel.media?.saveMediaBuffer) {
        request.auto_delivery = true;
      }
      if (!confirm && api.runtime?.channel?.outbound?.loadAdapter) {
        progress = setTimeout(async () => {
          if (signal?.aborted) return;
          try {
            const outbound = await api.runtime.channel.outbound.loadAdapter(channel);
            if (finished || signal?.aborted) return;
            await outbound?.sendText?.({ ...target, text: images.length ? "收到，我正在看图。" : "收到，我正在核对这条消息。" });
          } catch { /* The actual reply still goes through the hook. */ }
        }, 3000);
      }
      let result;
      try {
        result = await submit(request, signal);
      } finally {
        finished = true;
        clearTimeout(progress);
      }
      if (request.auto_delivery && result?.delivery) {
        const poll = { peer, mid, delivery: result.delivery };
        void followDelivery(api, adapter, target, poll, submit, wait).catch(() => {
          api.logger?.warn("Weixin render notification could not be sent");
        });
        return reply(result.reply);
      }
      if (Buffer.isBuffer(result?.sheet)) {
        if (result.quoteId) {
          return { handled: true, reply: { text: "报价单 #" + result.quoteId + " 已保存到报价历史。",
            mediaUrl: await saveSheet(api, result.sheet) } };
        }
        const text = result.sync === "ok" && /^[a-f0-9]{8}$/.test(result.taskId)
          ? "已同步到图纸绘制 · 待绘制，未送审。任务编号：" + result.taskId
          : "线稿已生成，本次未同步到绘制任务。请发“查看草稿”核对原因。";
        return { handled: true, reply: { text, mediaUrl: await saveSheet(api, result.sheet) } };
      }
      if (!Buffer.isBuffer(result)) return await menuReply(api, message, result, ctx.hookInvocation?.signal);
      return { handled: true, reply: { mediaUrl: await saveSheet(api, result) } };
    } catch {
      return reply("暂时无法确认 ERP 接单结果，请先查看草稿。");
    }
  }
}

export default {
  id: "door-weixin",
  name: "西州微信接单",
  register(api) { registerBridge(api); },
};
