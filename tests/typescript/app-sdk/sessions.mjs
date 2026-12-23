import assert from "node:assert/strict";
import { createClient } from "@example/api";

const sockets = [];
const api = createClient({
  baseUrl: process.argv[2],
  websocket: {
    socketFactory: (url, protocols) => {
      const socket = new WebSocket(url, protocols);
      sockets.push(socket);
      return socket;
    },
  },
});
try {
  assert.deepEqual(await api.jobs.list(), ["build"]);
  assert.equal(sockets.length, 1);

  // A session runs its namespace, children included, on a socket of its own.
  const terminal = await api.terminal.connect();
  assert.equal(terminal.state, "connected");
  assert.equal(sockets.length, 2);
  assert.equal(await terminal.write({ data: "ls" }), "ls");
  await using output = await terminal.output();
  assert.deepEqual((await output.next()).value, { data: "$ " });
  await using updates = await api.jobs.updates({ prefix: "next:" });
  assert.deepEqual((await updates.next()).value, { data: "next:build" });
  assert.equal(await terminal.tabs.count(), 1);
  assert.deepEqual(await api.terminal.history(), ["ls"]);
  assert.equal(sockets.length, 2);
  await terminal.close();
  await terminal.closed;
  assert.equal(terminal.state, "closed");
  assert.ok(sockets[1].readyState >= WebSocket.CLOSING);
  await assert.rejects(terminal.write({ data: "ls" }), { name: "AbortError" });
  assert.deepEqual(await api.jobs.list(), ["build"]);
  assert.equal(sockets[0].readyState, WebSocket.OPEN);

  const scope = new AbortController();
  const scoped = await api.terminal.connect({ signal: scope.signal });
  scope.abort();
  await scoped.closed;
  assert.equal(scoped.state, "closed");
  await assert.rejects(api.terminal.connect({ signal: AbortSignal.abort() }), {
    name: "AbortError",
  });

  const owned = await api.terminal.connect();
  await api.close();
  await owned.closed;
  assert.equal(owned.state, "closed");
  await assert.rejects(api.terminal.connect(), { name: "AbortError" });
} finally {
  await api.close();
}
