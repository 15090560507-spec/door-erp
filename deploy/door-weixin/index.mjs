import { createHash } from "node:crypto";
import { readFile, realpath, stat } from "node:fs/promises";
import { homedir } from "node:os";
import { join, sep } from "node:path";

const channel = "openclaw-weixin";
const maxSheetBytes = 10 * 1024 * 1024;
const url = "http://127.0.0.1:18089/api/door-intake/weixin/message";
const reply = text => ({ handled: true, reply: { text } });

async function menuReply(api, message, result, signal) {
  const command = message.text.replace(/^[。！! ]+|[。！! ]+$/g, "");
  if (message.paths.length || !["菜单", "网址"].includes(command) || !result.startsWith("西州 ERP\n")) {
    return reply(result);
  }
  const lines = result.split("\n");
  const home = lines[1];
  if (!/^https:\/\/[^\s?#]+\/$/.test(home)) return reply(result);
  if (command === "网址") return reply(home);

  // Only split the ERP's fixed menu, never links in customer text or AI replies.
  const links = [home];
  const labels = ["西州 ERP"];
  const notes = [];
  for (let i = 2; i < lines.length; i++) {
    const link = lines[i + 1];
    if (link?.startsWith(home + "?wx=") && /^(entry|drafts|render|quote|[0-9a-f]{24})$/.test(link.slice(home.length + 4))) {
      labels.push(lines[i]);
      links.push(link);
      i++;
    } else {
      if (lines[i].includes("https://")) return reply(result);
      notes.push(lines[i]);
    }
  }
  if (links.length < 2 || links.length > 6) return reply(result);
  const guide = "链接顺序：" + labels.map((name, i) => (i + 1) + ". " + name).join("、") + "\n" + notes.join("\n").trim();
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
    if ([400, 403, 409, 502, 503].includes(response.status)) {
      const result = await response.json();
      if (typeof result.detail === "string") return result.detail;
    }
    throw Error("request failed");
  }
  if (response.headers.get("content-type")?.split(";")[0] === "image/jpeg") {
    const size = Number(response.headers.get("content-length"));
    if (size > maxSheetBytes) return "线稿过大，请在 ERP 中查看。";
    const jpeg = Buffer.from(await response.arrayBuffer());
    if (jpeg.length > maxSheetBytes || (size && jpeg.length !== size) ||
        jpeg.length < 4 || jpeg.readUInt16BE(0) !== 0xffd8 || jpeg.readUInt16BE(jpeg.length - 2) !== 0xffd9) {
      throw Error("invalid sheet");
    }
    return jpeg;
  }
  const result = await response.json();
  if (typeof result.reply !== "string" || !result.reply) throw Error("missing reply");
  return result.reply;
}

export function registerBridge(api, submit = send) {
  // cleanedBody may contain an envelope or quoted history. Only forward the
  // original message_received event for this account and direct conversation.
  const pending = new Map();
  api.on("message_received", (event, ctx) => {
    if (ctx.channelId !== channel || !ctx.accountId || !event.from || !event.messageId) return;
    const key = ctx.sessionKey || event.sessionKey;
    const suffix = ":" + channel + ":" + ctx.accountId.toLowerCase() + ":direct:" + event.from.toLowerCase();
    if (!key?.endsWith(suffix)) return;
    const queue = pending.get(key) || [];
    if (queue.some(m => m.mid === event.messageId)) return;
    if (pending.size >= 256 && !pending.has(key)) pending.delete(pending.keys().next().value);
    const meta = event.metadata || {};
    queue.push({
      received: Date.now(), mid: event.messageId, text: event.content.trim(),
      from: event.from, accountId: ctx.accountId,
      peer: createHash("sha256").update(suffix).digest("hex"),
      paths: meta.mediaPaths || (meta.mediaPath ? [meta.mediaPath] : []),
      types: meta.mediaTypes || [meta.mediaType],
    });
    pending.set(key, queue.slice(-12));
  });

  api.on("before_agent_reply", async (event, ctx) => {
    const key = ctx.sessionKey;
    if (ctx.messageProvider !== channel && ctx.channel !== channel && !key?.includes(":" + channel + ":")) return;
    const queue = (pending.get(key) || []).filter(m => Date.now() - m.received < 180000);
    const body = event.cleanedBody.trim();
    let index = queue.findIndex(m => m.text === body);
    if (index < 0) {
      // Match the complete message after a host envelope, not digits inside a size or timestamp.
      const matches = queue.filter(m => m.text && (body.endsWith("\n" + m.text) || body.endsWith("] " + m.text)));
      if (matches.length === 1) index = queue.indexOf(matches[0]);
    }
    if (index < 0 && queue.length === 1 && queue[0].paths.length && (!body || body === "[图片]")) index = 0;
    if (index < 0) return reply("未匹配到独立的微信原消息，本条未入单。请单独重发一条。");
    const [message] = queue.splice(index, 1);
    if (queue.length) pending.set(key, queue);
    else pending.delete(key);
    const { peer, mid, paths, types } = message;
    let text = message.text;
    if (text === "[语音]") return reply("这条语音没有转写文字，请在微信转成文字后发送。");
    if (text === "[图片]") text = "";
    if (["[文件]", "[视频]"].includes(text)) return reply("请发送文字或 JPG、PNG、WebP 截图。");
    const files = paths.filter((_, i) => types[i]?.startsWith("image"));
    if (!text && !files.length) return reply("没有取得图片，请重新发送或用文字补充。");
    if (files.length > 3) return reply("每次最多发送 3 张图片。");
    let images;
    try {
      images = await Promise.all(files.map(imageUrl));
    } catch {
      return reply("未能读取图片，请重新发送 8 MB 以内的 JPG、PNG 或 WebP。");
    }
    try {
      const result = await submit({ peer, mid, text, images }, ctx.hookInvocation?.signal);
      if (!Buffer.isBuffer(result)) return await menuReply(api, message, result, ctx.hookInvocation?.signal);
      // Only the host creates the outbound path; no customer-supplied filename or public URL.
      const saved = await api.runtime.channel.media.saveMediaBuffer(
        result, "image/jpeg", "outbound", maxSheetBytes, "order-sheet.jpg",
      );
      return { handled: true, reply: { mediaUrl: saved.path } };
    } catch {
      return reply("暂时无法确认 ERP 接单结果，请先查看草稿。");
    }
  }, { eligibleTriggers: ["user"], timeoutMs: 130000 });
}

export default {
  id: "door-weixin",
  name: "西州微信接单",
  register(api) { registerBridge(api); },
};
