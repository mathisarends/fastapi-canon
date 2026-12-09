import assert from "node:assert/strict";
import { createClient } from "@example/api";

const sockets = [];
let sharedClosed;
const closing = new Promise((resolve) => (sharedClosed = resolve));
const api = createClient({
  baseUrl: process.argv[2],
  rpc: {
    socketFactory: (url, protocols) => {
      const socket = new WebSocket(url, protocols);
      sockets.push(socket);
      return socket;
    },
    onStateChange: (server, state) => {
      if (state === "closed") sharedClosed(server);
    },
  },
});
try {
  assert.equal(sockets.length, 0);
  await Promise.all([api.tasks.list(), api.tasks.list()]);
  assert.equal(sockets.length, 1);
  const controller = new AbortController();
  const updates = api.tasks
    .updated({ signal: controller.signal })
    [Symbol.asyncIterator]();
  const update = updates.next();
  await api.tasks.create({ title: "sdk event" });
  assert.equal((await update).value.task.title, "sdk event");
  const pending = assert.rejects(updates.next(), { name: "AbortError" });
  controller.abort();
  await pending;
  assert.equal(sockets[0].readyState, WebSocket.OPEN);

  // A dedicated connection opens its own sockets and closes on its own.
  const shared = sockets.length;
  const session = await api.connect();
  assert.equal(session.state, "connected");
  assert.ok(sockets.length > shared);
  const tab = await session.browser.tabs.open({ url: "https://example.com" });
  assert.equal(tab.url, "https://example.com");
  await session.close();
  await session.closed;
  assert.equal(session.state, "closed");
  assert.ok(sockets.slice(shared).every((s) => s.readyState >= WebSocket.CLOSING));
  await assert.rejects(session.tasks.list(), { name: "AbortError" });
  await api.tasks.list();
  assert.equal(sockets[0].readyState, WebSocket.OPEN);

  const scope = new AbortController();
  const scoped = await api.connect({ signal: scope.signal });
  scope.abort();
  await scoped.closed;
  assert.equal(scoped.state, "closed");
  await assert.rejects(api.connect({ signal: AbortSignal.abort() }), {
    name: "AbortError",
  });

  // The next call replaces a shared connection that closed for good.
  sockets[0].close();
  assert.equal(await closing, "production");
  await new Promise((resolve) => setTimeout(resolve, 0));
  const replaced = sockets.length;
  await api.tasks.list();
  assert.equal(sockets.length, replaced + 1);
  const owned = await api.connect();

  const frames = await api.browser.screencast.frames();
  assert.deepEqual(
    [...new Uint8Array(await frames.receive())],
    [255, 216, 255, 217],
  );
  await frames.close();

  const channel = await api.browser.cdp();
  await channel.send("sdk echo");
  assert.equal(await channel.receive(), "sdk echo");
  const closed = assert.rejects(channel.receive());
  await api.close();
  await closed;
  await owned.closed;
  assert.equal(owned.state, "closed");
  await assert.rejects(api.browser.cdp(), { name: "AbortError" });
  await assert.rejects(api.connect(), { name: "AbortError" });
} finally {
  await api.close();
}
