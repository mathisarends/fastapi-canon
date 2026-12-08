import assert from "node:assert/strict";
import { createClient } from "@example/api";

const sockets = [];
const api = createClient({
  baseUrl: process.argv[2],
  rpc: {
    socketFactory: (url, protocols) => {
      const socket = new WebSocket(url, protocols);
      sockets.push(socket);
      return socket;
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
