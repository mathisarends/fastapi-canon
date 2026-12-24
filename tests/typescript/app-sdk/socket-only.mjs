import assert from "node:assert/strict";
import { createClient } from "./dist/index.js";

const baseUrl = process.argv[2];
const opened = [];
const api = createClient({
  baseUrl,
  websocket: {
    socketFactory() {
      throw new Error("Unexpected WebSocket connection");
    },
    socketConnectionFactory(url, protocols) {
      opened.push([String(url), protocols]);
      return new WebSocket(url, protocols);
    },
  },
});
assert.deepEqual(opened, []);
const chatUrl = api.sessions.chatUrl({ room: "a?#b" });
assert.equal(chatUrl, baseUrl.replace("http:", "ws:") + "/sessions/a%3F%23b");
const own = new WebSocket(chatUrl, ["demo.v1"]);
own.addEventListener("open", () => own.close());
await new Promise((resolve) => own.addEventListener("close", resolve));
assert.equal(own.protocol, "demo.v1");
assert.throws(() => api.sessions.chatUrl({}), /room/);
assert.equal(
  api.sessions.chatUrl({ room: "lobby", loud: true, tone: "asking" }),
  baseUrl.replace("http:", "ws:") + "/sessions/lobby?loud=true&tone=asking",
);
assert.deepEqual(opened, []);
const stopped = AbortSignal.abort();
await assert.rejects(api.sessions.chat({ room: "no" }, { signal: stopped }), {
  name: "AbortError",
});
assert.deepEqual(opened, []);
const chat = await api.sessions.chat({ room: "lobby" });
assert.deepEqual(opened, [
  [baseUrl.replace("http:", "ws:") + "/sessions/lobby", ["demo.v1"]],
]);
assert.equal(await chat.receive(), "lobby");
await chat.send("hello");
assert.equal(await chat.receive(), "hello");
await chat.close();
await assert.rejects(api.sessions.chat(), /room/);
assert.equal(opened.length, 1);
const controller = new AbortController();
const other = await api.sessions.chat(
  { room: "a?#b", loud: true },
  { signal: controller.signal },
);
assert.equal(await other.receive(), "A?#B");
const pending = assert.rejects(other.receive());
controller.abort();
await pending;
if (process.argv[3] === "True") {
  await assert.rejects(
    api.screen.snapshots({ room: "no" }, { signal: stopped }),
    { name: "AbortError" },
  );
  const frames = await api.screen.snapshots({ room: "a?#b" });
  assert.equal(new TextDecoder().decode(await frames.receive()), "a?#b");
  assert.equal(new TextDecoder().decode(await frames.receive()), "jpeg");
  await frames.close();
  const tagged = await api.screen.snapshots({
    room: "lobby",
    mode: "png",
    frameTag: ["a&b", "c"],
    "max-width": 80,
    class: "old",
  });
  await tagged.receive();
  assert.equal(new TextDecoder().decode(await tagged.receive()), "png,a&b,c");
  assert.equal(new TextDecoder().decode(await tagged.receive()), "80,old");
  await tagged.close();
}
await api.close();
