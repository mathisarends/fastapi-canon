import assert from "node:assert/strict";
import {
  ApiError,
  createClient,
  ProtocolError,
  TransportError,
  WebSocketError,
  WebSocketConnectError,
} from "@example/api";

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
const offline = createClient({
  baseUrl: process.argv[2],
  websocket: {
    socketFactory() {
      throw new Error("refused");
    },
  },
});
await assert.rejects(offline.terminal.connect(), (error) => {
  assert.equal(error.name, "WebSocketConnectError");
  assert.equal(error.permanent, false);
  for (const type of [
    WebSocketConnectError,
    WebSocketError,
    TransportError,
    ApiError,
  ])
    assert.ok(error instanceof type, type.name);
  return !(error instanceof ProtocolError);
});
await offline.close();
try {
  assert.equal(await api.health(), "available");
  assert.equal(await api.jobs.signal(), "ready");
  const ticks = [];
  for await (const tick of api.ticks()) ticks.push(tick.data);
  assert.deepEqual(ticks, ["tick"]);
  assert.equal(sockets.length, 0);
  assert.equal(await api.ping(), "pong");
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

// Sessions refused together share one renewal, even if one stops waiting.
let refusals = 2;
let renewals = 0;
let renewed;
const renewing = new Promise((resolve) => (renewed = resolve));
const recovering = createClient({
  baseUrl: process.argv[2],
  auth: {
    onCredentialsExpired: () => {
      renewals++;
      return renewing;
    },
  },
  websocket: {
    socketFactory: (url, protocols) => {
      if (refusals-- <= 0) return new WebSocket(url, protocols);
      const socket = Object.assign(new EventTarget(), { readyState: 0, close() {} });
      queueMicrotask(() => socket.dispatchEvent(new Event("error")));
      return socket;
    },
  },
});
try {
  const abandoned = new AbortController();
  const first = recovering.terminal.connect({ signal: abandoned.signal });
  const second = recovering.terminal.connect();
  await new Promise((resolve) => setTimeout(resolve, 0));
  abandoned.abort();
  await assert.rejects(first, { name: "AbortError" });
  renewed();
  assert.equal(await (await second).write({ data: "ls" }), "ls");
  assert.equal(renewals, 1);
} finally {
  await recovering.close();
}

for (const closeTransport of [undefined, true]) {
  let closes = 0;
  const custom = createClient({
    baseUrl: "https://unused.test",
    websocket: {
      transports: {
        async request(method, params) {
          if (method === "terminal.write") return params.data;
          assert.equal(method, "ping");
          return "from adapter";
        },
        async *streamMessages() {},
        async close() {
          closes++;
        },
      },
      closeTransport,
    },
  });
  assert.equal(await custom.ping(), "from adapter");
  const session = await custom.terminal.connect();
  assert.equal(await session.write({ data: "hello" }), "hello");
  await session.close();
  assert.equal(closes, 0);
  assert.equal(await custom.ping(), "from adapter");
  await custom.close();
  await custom.close();
  assert.equal(closes, closeTransport ? 1 : 0);
}
