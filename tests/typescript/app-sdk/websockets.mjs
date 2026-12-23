import assert from "node:assert/strict";
import { createClient } from "@example/api";

const sockets = [];
let sharedClosed;
const closing = new Promise((resolve) => (sharedClosed = resolve));
const api = createClient({
  baseUrl: process.argv[2],
  websocket: {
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
  await using updates = await api.tasks.updated({ signal: controller.signal });
  await using other = await api.tasks.updated();
  await api.tasks.create({ title: "first" });
  assert.equal((await updates.next()).value.task.title, "first");
  assert.equal((await other.next()).value.task.title, "first");
  const pending = updates.next();
  controller.abort();
  assert.equal((await pending).done, true);
  await updates.closed;
  assert.equal(sockets[0].readyState, WebSocket.OPEN);
  await api.tasks.create({ title: "second" });
  assert.equal((await other.next()).value.task.title, "second");
  await other.close();

  // The next call replaces a shared connection that closed for good.
  sockets[0].close();
  assert.equal(await closing, "production");
  await new Promise((resolve) => setTimeout(resolve, 0));
  const replaced = sockets.length;
  await api.tasks.list();
  assert.equal(sockets.length, replaced + 1);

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
  await assert.rejects(api.browser.cdp(), { name: "AbortError" });
} finally {
  await api.close();
}

// A browser reports a refused handshake as an error without a status.
function refused() {
  const socket = Object.assign(new EventTarget(), { readyState: 0, close() {} });
  queueMicrotask(() => socket.dispatchEvent(new Event("error")));
  return socket;
}
let refusals = 2;
let renewals = 0;
const starting = createClient({
  baseUrl: process.argv[2],
  auth: { onCredentialsExpired: () => void renewals++ },
  websocket: {
    reconnect: true,
    reconnectRandom: () => 0,
    socketFactory: (url, protocols) =>
      refusals-- > 0 ? refused() : new WebSocket(url, protocols),
  },
});
try {
  await using updates = await starting.tasks.updated();
  await starting.tasks.create({ title: "late" });
  assert.equal((await updates.next()).value.task.title, "late");
  assert.equal(renewals, 1);
} finally {
  await starting.close();
}
