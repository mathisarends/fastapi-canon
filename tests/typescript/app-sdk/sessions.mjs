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
  const { signal } = api.jobs;
  assert.equal(await signal(), "ready");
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
      const socket = Object.assign(new EventTarget(), {
        readyState: 0,
        close() {},
      });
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

// A handshake refused during an HTTP renewal waits for it and connects again.
{
  const refusing = Promise.withResolvers();
  let handshakes = 0;
  let healthChecks = 0;
  let shared = 0;
  const mixed = createClient({
    baseUrl: process.argv[2],
    fetch: async (url, init) =>
      healthChecks++ ? fetch(url, init) : new Response(null, { status: 401 }),
    auth: {
      async onCredentialsExpired({ client }) {
        shared++;
        refusing.resolve();
        await new Promise((resolve) => setTimeout(resolve, 20));
        // Its own connection works while the shared one waits.
        assert.equal(await client.ping(), "pong");
      },
    },
    websocket: {
      socketFactory: (url, protocols) => {
        if (handshakes++) return new WebSocket(url, protocols);
        const socket = Object.assign(new EventTarget(), {
          readyState: 0,
          close() {},
        });
        void refusing.promise.then(() => socket.dispatchEvent(new Event("error")));
        return socket;
      },
    },
  });
  try {
    const pong = mixed.ping();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(handshakes, 1);
    assert.equal(await mixed.health(), "available");
    assert.equal(await pong, "pong");
    assert.equal(shared, 1);
    assert.equal(handshakes, 3);
  } finally {
    await mixed.close();
  }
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

function streamAdapter() {
  let readers = 0;
  let nextId = 0;
  const cancellations = [];
  const messages = [];
  let ready = Promise.withResolvers();
  let active = Promise.withResolvers();
  return {
    cancellations,
    get readers() {
      return readers;
    },
    async opening() {
      const current = await active.promise;
      active = Promise.withResolvers();
      return current;
    },
    async publish(streamId, data, method = "jobs.updates") {
      const delivered = Promise.withResolvers();
      messages.push({
        message: { method, params: { streamId, payload: { data } } },
        delivered,
      });
      ready.resolve();
      await delivered.promise;
    },
    async request(method, params) {
      if (method.endsWith(".open")) {
        const streamId = String(++nextId);
        const gate = Promise.withResolvers();
        active.resolve({ streamId, acknowledge: gate.resolve });
        await gate.promise;
        return { streamId };
      }
      assert.ok(method.endsWith(".cancel"));
      cancellations.push(params.streamId);
    },
    async *streamMessages(signal) {
      readers++;
      const wake = () => ready.resolve();
      signal.addEventListener("abort", wake);
      try {
        while (!signal.aborted) {
          if (!messages.length) await ready.promise;
          ready = Promise.withResolvers();
          const item = messages.shift();
          if (!item) continue;
          yield item.message;
          item.delivered.resolve();
        }
      } finally {
        readers--;
        signal.removeEventListener("abort", wake);
      }
    },
    async close() {},
  };
}

for (const bothPending of [false, true]) {
  const transport = streamAdapter();
  const overflows = [];
  const client = createClient({
    baseUrl: "https://unused.test",
    websocket: {
      transports: transport,
      streamQueueSize: 1,
      onStreamOverflow: (...args) => overflows.push(args),
    },
  });
  const a = client.jobs.updates();
  const left = await transport.opening();
  if (!bothPending) {
    left.acknowledge();
    await a;
  }
  const b = client.jobs.updates();
  const right = await transport.opening();
  await transport.publish(left.streamId, "left");
  await transport.publish(right.streamId, "right");
  right.acknowledge();
  left.acknowledge();
  assert.equal((await (await a).next()).value.data, "left");
  assert.equal((await (await b).next()).value.data, "right");
  assert.deepEqual(overflows, []);
  assert.equal(transport.readers, 1);
  await client.close();
  assert.deepEqual(transport.cancellations.sort(), ["1", "2"]);
}

for (const streamOverflow of ["error", "drop_oldest"]) {
  const transport = streamAdapter();
  const overflows = [];
  const client = createClient({
    baseUrl: "https://unused.test",
    websocket: {
      transports: transport,
      streamQueueSize: 1,
      streamOverflow,
      onStreamOverflow: (...args) => overflows.push(args),
    },
  });
  const a = client.jobs.updates();
  const left = await transport.opening();
  const b = client.jobs.updates();
  const right = await transport.opening();
  await transport.publish(left.streamId, "discard");
  await transport.publish(right.streamId, "right");
  await transport.publish(left.streamId, "left");
  left.acknowledge();
  right.acknowledge();
  assert.equal((await (await b).next()).value.data, "right");
  const next = (await a).next();
  if (streamOverflow === "error")
    await assert.rejects(next, { code: "stream_overflow" });
  else assert.equal((await next).value.data, "left");
  assert.deepEqual(overflows, [["jobs.updates", 1, "subscriber"]]);
  await client.close();
}

for (const closed of [0, 1]) {
  const transport = streamAdapter();
  const client = createClient({
    baseUrl: "https://unused.test",
    websocket: { transports: transport },
  });
  const sessions = [
    await client.terminal.connect(),
    await client.terminal.connect(),
  ];
  const streams = [];
  const ids = [];
  for (const session of sessions) {
    const pending = session.output();
    const { streamId, acknowledge } = await transport.opening();
    ids.push(streamId);
    acknowledge();
    streams.push(await pending);
  }
  assert.equal(transport.readers, 1);
  await transport.publish(ids[1], "second", "terminal.output");
  await transport.publish(ids[0], "first", "terminal.output");
  assert.deepEqual(
    await Promise.all(
      streams.map(async (stream) => (await stream.next()).value.data),
    ),
    ["first", "second"],
  );

  const live = 1 - closed;
  await sessions[closed].close();
  assert.deepEqual(transport.cancellations, [ids[closed]]);
  assert.equal(transport.readers, 1);
  await transport.publish(ids[live], "alive", "terminal.output");
  assert.equal((await streams[live].next()).value.data, "alive");
  await sessions[live].close();
  assert.equal(transport.readers, 0);
  assert.deepEqual(transport.cancellations.sort(), ["1", "2"]);
  await assert.rejects(
    client.terminal.connect({ reconnect: true }),
    /WebSocketAdapter/,
  );
  await assert.rejects(
    client.terminal.connect({ onStateChange() {} }),
    /WebSocketAdapter/,
  );
  await client.close();
}

{
  const transport = streamAdapter();
  const request = transport.request;
  let cancelled;
  transport.request = async (method, params, options) => {
    if (method.endsWith(".cancel")) {
      cancelled = options.signal;
      return new Promise(() => {});
    }
    return request(method, params, options);
  };
  const client = createClient({
    baseUrl: "https://unused.test",
    websocket: { transports: transport },
  });
  const session = await client.terminal.connect();
  const pending = session.output();
  (await transport.opening()).acknowledge();
  await pending;
  let timer;
  try {
    await Promise.race([
      session.close(),
      new Promise((_, reject) => {
        timer = setTimeout(
          () => reject(new Error("blocked stream cancellation")),
          2000,
        );
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
  assert.equal(cancelled.aborted, true);
  assert.equal(transport.readers, 0);
  await client.close();
}

for (const options of [{ reconnect: true }, { onStateChange() {} }]) {
  assert.throws(
    () =>
      createClient({
        baseUrl: "https://unused.test",
        websocket: { transports: streamAdapter(), ...options },
      }),
    /WebSocketAdapter/,
  );
}

{
  const transport = streamAdapter();
  const client = createClient({
    baseUrl: "https://unused.test",
    websocket: { transports: transport },
  });
  const a = client.jobs.updates();
  const left = await transport.opening();
  left.acknowledge();
  const first = await a;
  const b = client.jobs.updates();
  const right = await transport.opening();
  const request = transport.request.bind(transport);
  transport.request = async (method, params) => {
    if (method.endsWith(".cancel") && params.streamId === left.streamId) {
      await transport.publish(left.streamId, "late");
      await transport.publish(right.streamId, "first message");
    }
    return request(method, params);
  };
  await first.close();
  right.acknowledge();
  const second = await b;
  await transport.publish(right.streamId, "next message");
  assert.equal((await second.next()).value.data, "first message");
  assert.equal((await second.next()).value.data, "next message");
  await client.close();
}
