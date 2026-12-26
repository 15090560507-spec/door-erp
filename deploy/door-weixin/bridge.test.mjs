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
