import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, mkdir, writeFile, unlink, rmdir } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { registerBridge } from "./index.mjs";

function fixture(result = "门要做什么颜色？", runtime, wait) {
  const hooks = {};
  const messages = [];
  registerBridge({ runtime, on(key, handler) { hooks[key] = handler; } }, async msg => {
    messages.push(msg);
    return typeof result === "function" ? result(msg) : result;
  }, wait);
  const context = (accountId, peer) => ({
    channelId: "openclaw-weixin", messageProvider: "openclaw-weixin", accountId,
    sessionKey: "agent:main:openclaw-weixin:" + accountId + ":direct:" + peer,
  });
  return { hooks, messages, context };
}

const home = "https://124.223.87.161/";
const urls = [home, ...["entry", "drafts", "render", "quote", "a".repeat(24)].map(id => home + "?wx=" + id)];
const menu = [
  "西州 ERP", urls[0], "图纸录入", urls[1], "微信草稿", urls[2], "效果渲染", urls[3], "报价系统", urls[4],
  "", "接单指令：新单、查看草稿", "", "核对本单", urls[5],
].join("\n");

function menuFixture(sendText, result = menu) {
  const { hooks, context, messages } = fixture(result, { channel: { outbound: {
    async loadAdapter(id) {
      assert.equal(id, "openclaw-weixin");
      return { sendText };
    },
  } } });
  async function ask(content, account = "a", signal) {
    const from = "owner-" + account;
    const ctx = context(account, from);
    hooks.message_received({ from, content, messageId: "42" }, ctx);
    return hooks.before_agent_reply({ cleanedBody: content }, { ...ctx, hookInvocation: { signal } });
  }
  return { ask, messages };
}

test("explicit menu sends one URL per bubble to the original account and peer", async () => {
  const sent = [];
  const { ask, messages } = menuFixture(async msg => {
    sent.push(msg);
    return { messageId: "ok" };
  });
  await Promise.all(["a", "b"].map(async account => {
    const last = await ask("菜单！", account);
    const own = sent.filter(m => m.accountId === account);
    assert.ok(own.every(m => m.to === "owner-" + account));
    assert.match(own[0].text, /西州 ERP.*图纸录入.*微信草稿.*效果渲染.*报价系统.*核对本单/);
    assert.match(own[0].text, /接单指令/);
    assert.doesNotMatch(own[0].text, /https:/);
    assert.deepEqual([...own.slice(1).map(m => m.text), last.reply.text], urls);
  }));
  assert.equal(messages.length, 2);
  assert.ok(messages.every(m => !("from" in m) && !("accountId" in m)));
});

const bindingGuide = "请先在 ERP 的微信草稿中生成绑定码并发送绑定指令。";
const publicMenu = menu.split("\n\n")[0];

test("website command is a bare link; greetings split the same way as the menu", async () => {
  const sent = [];
  const sendText = async msg => sent.push(msg.text);
  const { ask } = menuFixture(sendText);
  assert.equal((await ask("网址")).reply.text, home);
  assert.deepEqual(sent, []);
  for (const command of ["你好！", "您好", "erp", "打开ERP"]) {
    const last = await ask(command);
    assert.deepEqual([...sent.splice(0).slice(1), last.reply.text], urls);
  }
});

test("binding and unbound menus keep instructions before five standalone public URLs", async () => {
  const success = "已绑定 ERP 账号：测试销售（test）。直接发客户、门型和尺寸就可以了。";
  for (const [command, text, guide] of [
    ["绑定 012345abcdef", success + "\n\n" + publicMenu, success],
    ["菜单", bindingGuide + "\n" + publicMenu, bindingGuide],
  ]) {
    const sent = [];
    const { ask } = menuFixture(async msg => sent.push(msg.text), text);
    const last = await ask(command);
    assert.ok(sent[0].startsWith(guide + "\n链接顺序："));
    assert.doesNotMatch(sent[0], /https:|012345abcdef/);
    assert.deepEqual([...sent.slice(1), last.reply.text], urls.slice(0, 5));
    assert.equal((await menuFixture(undefined, text).ask(command)).reply.text, text);
  }
});

test("unbound and account status replies isolate the drafts URL on IP and HTTPS domain", async () => {
  const status = "已绑定 ERP 账号：测试销售（test）\n近 30 天微信草稿：2 份";
  for (const command of ["1", "查询绑定", "绑定状态", "查看绑定"]) {
    const guide = command === "1" ? bindingGuide : status;
    const link = command === "1" ? urls[2] : "https://erp.example.com/?wx=drafts";
    const sent = [];
    const { ask } = menuFixture(async msg => sent.push(msg), guide + "\n" + link);
    assert.equal((await ask(command, "b")).reply.text, link);
    assert.deepEqual(sent.map(m => [m.accountId, m.to, m.text]), [["b", "owner-b", guide]]);
  }
});

test("do not isolate links in unrelated, malformed, or mixed-origin replies", async () => {
  const sent = [];
  const sendText = async msg => sent.push(msg);
  const unbound = "请先绑定。\n" + menu;
  assert.equal((await menuFixture(sendText, unbound).ask("菜单")).reply.text, unbound);
  const other = menu.replace(urls[1], "https://other.invalid/");
  assert.equal((await menuFixture(sendText, other).ask("菜单")).reply.text, other);
  for (const text of [menu, bindingGuide + "\nhttps://erp.example.com@other.invalid/?wx=drafts",
    bindingGuide + "\n" + urls[2] + "&extra=1", "绑定码无效或已过期，请在 ERP 重新生成。"]) {
    assert.equal((await menuFixture(sendText, text).ask("随便问问")).reply.text, text);
  }
  assert.deepEqual(sent, []);
});

test("failed menu deliveries fall back without resending successful links", async () => {
  const unavailable = menuFixture(undefined);
  assert.equal((await unavailable.ask("菜单")).reply.text, menu);
  const { ask } = menuFixture(async ({ text }) => {
    if (text === urls[2]) throw Error("offline");
    return { messageId: "ok" };
  });
  const result = await ask("菜单");
  assert.deepEqual(result.reply.text.split("\n").filter(line => line.startsWith("https:")), urls.slice(2));
});

test("cancellation stops menu delivery, including the final private link", async () => {
  const controller = new AbortController();
  const { ask } = menuFixture(async () => { controller.abort(); });
  assert.deepEqual(await ask("菜单", "a", controller.signal), { handled: true });
  const cancelled = menuFixture(async () => ({ messageId: "" }));
  assert.deepEqual(await cancelled.ask("菜单"), { handled: true });
});

test("only original direct messages, with distinct peer keys across accounts", async () => {
  const { hooks, messages, context } = fixture();
  for (const account of ["a", "b"]) {
    const ctx = context(account, "owner");
    hooks.message_received({ from: "owner", content: "宽1800", messageId: "12" }, ctx);
    const r = await hooks.before_agent_reply({ cleanedBody: "[metadata] 宽1800" }, ctx);
    assert.equal(r.reply.text, "门要做什么颜色？");
  }
  assert.equal(messages[0].text, "宽1800");
  assert.notEqual(messages[0].peer, messages[1].peer);
  assert.equal(messages[0].mid, "12");
  assert.equal(await hooks.before_agent_reply({ cleanedBody: "hello" }, { channel: "webchat" }), undefined);
});

test("a printed draft is sent from the host outbound media store", async () => {
  const jpg = Buffer.from([255, 216, 255, 217]);
  const runtime = { channel: { media: { async saveMediaBuffer(buffer, mime, folder) {
    assert.equal(buffer, jpg);
    assert.equal(mime, "image/jpeg");
    assert.equal(folder, "outbound");
    return { path: "/media/outbound/printed.jpg" };
  } } } };
  const { hooks, context } = fixture(jpg, runtime);
  const ctx = context("a", "owner");
  hooks.message_received({ from: "owner", content: "生成线稿", messageId: "14" }, ctx);
  const result = await hooks.before_agent_reply({ cleanedBody: "生成线稿" }, ctx);
  assert.deepEqual(result, { handled: true, reply: { mediaUrl: "/media/outbound/printed.jpg" } });
});

test("a confirmed quote delivers a JPG and its ERP history number", async () => {
  const runtime = { channel: { media: { async saveMediaBuffer() { return { path: "/outbound/quote.jpg" }; } } } };
  const { hooks, context } = fixture({ sheet: Buffer.from("jpeg"), quoteId: "42" }, runtime);
  const ctx = context("a", "owner");
  hooks.message_received({ from: "owner", content: "确认报价", messageId: "16" }, ctx);
  const { reply } = await hooks.before_agent_reply({ cleanedBody: "确认报价" }, ctx);
  assert.equal(reply.mediaUrl, "/outbound/quote.jpg");
  assert.match(reply.text, /报价单 #42.*报价历史/);
});

test("only synced line sheets carry a pending drawing ID", async () => {
  for (const sync of ["ok", "check"]) {
    const runtime = { channel: { media: { async saveMediaBuffer() { return { path: "/outbound/line.jpg" }; } } } };
    const { hooks, context } = fixture({ sheet: Buffer.from("jpeg"), sync, taskId: "abc12345" }, runtime);
    const ctx = context("a", "owner");
    hooks.message_received({ from: "owner", content: "生成线稿", messageId: "15" }, ctx);
    const { reply } = await hooks.before_agent_reply({ cleanedBody: "生成线稿" }, ctx);
    assert.equal(reply.mediaUrl, "/outbound/line.jpg");
    assert.match(reply.text, sync === "ok" ? /待绘制.*未送审.*abc12345/ : /未同步.*查看草稿/);
  }
});

function autoFixture(outcomes, failMedia = false) {
  const sent = [];
  const ticket = "c".repeat(32);
  const adapter = {
    async sendMedia(msg) {
      if (failMedia) throw Error("lost connection");
      sent.push(msg);
    },
    async sendText(msg) { sent.push(msg); },
  };
  const runtime = { channel: {
    outbound: { async loadAdapter() { return adapter; } },
    media: { async saveMediaBuffer(jpeg) { return { path: "/outbound/" + jpeg.length + ".jpg" }; } },
  } };
  const { hooks, context, messages } = fixture(msg => {
    if (!msg.delivery) return { reply: "正在生成", delivery: ticket };
    const outcome = outcomes.shift();
    if (outcome instanceof Error) throw outcome;
    return outcome;
  }, runtime, async () => {});
  async function confirm() {
    const ctx = context("account", "owner");
    hooks.message_received({ from: "owner", content: "确认", messageId: "42" }, ctx);
    const result = await hooks.before_agent_reply({ cleanedBody: "确认" }, ctx);
    assert.equal(result.reply.text, "正在生成");
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(messages[0].auto_delivery, true);
    for (const poll of messages.slice(1)) {
      assert.deepEqual(poll, { peer: messages[0].peer, mid: "42", delivery: ticket });
    }
  }
  return { confirm, sent, messages };
}

test("confirmation schedules one image to the original chat without another message", async () => {
  const { confirm, sent, messages } = autoFixture([
    { status: "pending" }, Error("transient"), Buffer.from([255, 216, 255, 217]),
  ]);
  await confirm();
  assert.equal(messages.length, 4);
  assert.deepEqual(sent, [{ cfg: undefined, to: "owner", accountId: "account", mediaUrl: "/outbound/4.jpg", text: "" }]);
});

test("stale jobs stop silently and failed jobs never replay a paid request", async () => {
  const stale = autoFixture([{ status: "stale" }]);
  await stale.confirm();
  assert.deepEqual(stale.sent, []);
  const failed = autoFixture(["正面效果图生成失败"]);
  await failed.confirm();
  assert.equal(failed.sent[0].text, "正面效果图生成失败");
  const media = autoFixture([Buffer.from("jpeg")], true);
  await media.confirm();
  assert.match(media.sent[0].text, /查看效果图/);
  assert.equal(media.messages.length, 2);
});

test("without a media adapter confirmation keeps synchronous rendering", async () => {
  const { hooks, context, messages } = fixture("普通回复");
  const ctx = context("a", "owner");
  hooks.message_received({ from: "owner", content: "确认", messageId: "42" }, ctx);
  assert.equal((await hooks.before_agent_reply({ cleanedBody: "确认" }, ctx)).reply.text, "普通回复");
  assert.equal(messages[0].auto_delivery, undefined);
});

test("slow intake acknowledges receipt before the final reply without a second submission", async () => {
  const sent = [];
  let finish;
  const result = new Promise(resolve => { finish = resolve; });
  const runtime = { channel: { outbound: {
    async loadAdapter() { return { async sendText(msg) { sent.push(msg); finish("已核对"); } }; },
  } } };
  const { hooks, context, messages } = fixture(result, runtime);
  const ctx = context("a", "owner");
  hooks.message_received({ from: "owner", content: "宽1800", messageId: "42" }, ctx);
  const response = await hooks.before_agent_reply({ cleanedBody: "宽1800" }, ctx);
  assert.equal(response.reply.text, "已核对");
  assert.equal(messages.length, 1);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].to, "owner");
  assert.match(sent[0].text, /收到/);
});

test("a pending digit or image cannot replace a new order message", async () => {
  const { hooks, messages, context } = fixture();
  const ctx = context("a", "owner");
  hooks.message_received({ from: "owner", content: "1", messageId: "1" }, ctx);
  hooks.message_received({ from: "owner", content: "1800", messageId: "2" }, ctx);
  await hooks.before_agent_reply({ cleanedBody: "[metadata] 1800" }, ctx);
  await hooks.before_agent_reply({ cleanedBody: "1" }, ctx);
  hooks.message_received({ from: "owner", content: "[图片]", messageId: "3", metadata: { mediaPath: "pending" } }, ctx);
  await hooks.before_agent_reply({ cleanedBody: "新单" }, ctx);
  assert.deepEqual(messages.map(m => m.text), ["1800", "1"]);
});

test("Weixin image envelopes use staged bytes and stay ahead of the color follow-up", async t => {
  const state = await mkdtemp(join(tmpdir(), "door-weixin-test-"));
  const root = join(state, "media", "inbound");
  await mkdir(root, { recursive: true });
  const file = join(root, "swatch.jpg");
  const data = Buffer.from([255, 216, 4, 5, 255, 217]);
  await writeFile(file, data);
  const old = process.env.OPENCLAW_STATE_DIR;
  process.env.OPENCLAW_STATE_DIR = state;
  t.after(async () => {
    if (old === undefined) delete process.env.OPENCLAW_STATE_DIR;
    else process.env.OPENCLAW_STATE_DIR = old;
    await unlink(file);
    await rmdir(root);
    await rmdir(join(state, "media"));
    await rmdir(state);
  });
  const { hooks, messages, context } = fixture();
  const ctx = context("a", "owner");
  const text = "钱国军 效果图颜色参考这个 生成订单效果图";
  hooks.message_received({ from: "owner", content: text, messageId: "1" }, ctx);
  hooks.message_received({ from: "owner", content: "[图片]", messageId: "2",
    metadata: { mediaPath: file, mediaPaths: [] } }, ctx);
  hooks.message_received({ from: "owner", content: "如图颜色", messageId: "3" }, ctx);
  await Promise.all([text, "[media attached: /untrusted/path (image/jpeg)]\n<media:image>", "如图颜色"]
    .map(cleanedBody => hooks.before_agent_reply({ cleanedBody }, ctx)));
  assert.deepEqual(messages.map(m => [m.mid, m.text]), [["1", text], ["2", ""], ["3", "如图颜色"]]);
  assert.deepEqual(messages[1].images, ["data:image/jpeg;base64," + data.toString("base64")]);
  for (const messageId of ["4", "5"]) {
    hooks.message_received({ from: "owner", content: "<media:image>", messageId,
      metadata: { mediaPath: file, mediaType: "image/jpeg" } }, ctx);
  }
  await hooks.before_agent_reply({ cleanedBody: "[图片]" }, ctx);
  assert.equal(messages.length, 3);
  await hooks.before_agent_reply({ cleanedBody: "[图片]", messageId: "5" }, ctx);
  assert.equal(messages.at(-1).mid, "5");
  hooks.message_received({ from: "owner", content: "[图片]", messageId: "6",
    media: [{ path: file, kind: "image" }] }, ctx);
  assert.equal(await hooks.before_dispatch({ messageId: "6", isGroup: true }, ctx), undefined);
  assert.equal(await hooks.before_dispatch({ messageId: "6" }, { ...ctx, accountId: "other" }), undefined);
  const result = await hooks.before_dispatch({ messageId: "6", body: "decorated by the host" }, ctx);
  assert.deepEqual(result, { handled: true, text: "门要做什么颜色？" });
  assert.equal(messages.at(-1).mid, "6");
  assert.deepEqual(messages.at(-1).images, messages[1].images);
  assert.equal(await hooks.before_dispatch({ messageId: "6" }, ctx), undefined);
  hooks.message_received({ from: "owner", content: "重新生成效果图", messageId: "7", replyToId: "old",
    media: [{ path: file, contentType: "image/jpeg", messageId: "old" }], metadata: { mediaPaths: [file] } }, ctx);
  assert.equal(await hooks.before_dispatch({ messageId: "7" }, ctx), undefined);
  await hooks.before_agent_reply({ cleanedBody: "重新生成效果图" }, ctx);
  assert.equal(messages.at(-1).mid, "7");
  assert.equal(messages.at(-1).quoted, true);
  assert.deepEqual(messages.at(-1).images, []);
  await hooks.before_agent_reply({ cleanedBody: "metadata\n[media attached: " + file + " (image/jpeg)]\nimage instructions" }, ctx);
  assert.equal(messages.at(-1).mid, "4");
  assert.deepEqual(messages.at(-1).images, messages[1].images);
});

test("rejects wrong sender, group and paths outside incoming media", async () => {
  const { hooks, context, messages } = fixture();
  const ctx = context("a", "owner");
  for (const item of [{ from: "other" }, { from: "owner", metadata: { mediaPath: "/etc/passwd", mediaType: "image/*" } }]) {
    hooks.message_received({ ...item, content: "[图片]", messageId: "1" }, ctx);
    assert.equal((await hooks.before_agent_reply({ cleanedBody: "[图片]" }, ctx)).handled, true);
  }
  const group = { ...ctx, sessionKey: "agent:main:openclaw-weixin:a:group:owner" };
  hooks.message_received({ from: "owner", content: "张三", messageId: "2" }, group);
  await hooks.before_agent_reply({ cleanedBody: "张三" }, group);
  assert.deepEqual(messages, []);
});
