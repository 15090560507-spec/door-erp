import test from "node:test";
import assert from "node:assert/strict";
import { registerBridge } from "./index.mjs";

function fixture(result = "门要做什么颜色？", runtime) {
  const hooks = {};
  const messages = [];
  registerBridge({ runtime, on(key, handler) { hooks[key] = handler; } }, async msg => {
    messages.push(msg);
    return result;
  });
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

test("website command is a bare link; greetings and binding prompts remain unchanged", async () => {
  const sent = [];
  const sendText = async msg => sent.push(msg);
  const { ask } = menuFixture(sendText);
  assert.equal((await ask("网址")).reply.text, home);
  assert.equal((await ask("你好")).reply.text, menu);
  const unbound = "请先绑定。\n" + menu;
  assert.equal((await menuFixture(sendText, unbound).ask("菜单")).reply.text, unbound);
  const other = menu.replace(urls[1], "https://other.invalid/");
  assert.equal((await menuFixture(sendText, other).ask("菜单")).reply.text, other);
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
