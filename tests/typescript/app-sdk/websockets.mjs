import assert from "node:assert/strict";
import { ApiError, createClient, TransportError, WebSocketConnectError } from "@example/api";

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
function refused(status) {
  const socket = Object.assign(new EventTarget(), { readyState: 0, close() {} });
  const event = Object.assign(new Event("error"), { status });
  queueMicrotask(() => socket.dispatchEvent(event));
  return socket;
}

// Shared calls reject with the failure that ended their connection.
for (const [socketFactory, expected] of [
  [() => refused(403), { name: "WebSocketConnectError", permanent: true }],
  [
    () => {
      const socket = Object.assign(new EventTarget(), { readyState: 1, close() {} });
      socket.send = () =>
        queueMicrotask(() => socket.dispatchEvent(new Event("close")));
      return socket;
    },
    { name: "WebSocketConnectionLostError", sent: true },
  ],
]) {
  const failing = createClient({
    baseUrl: process.argv[2],
    websocket: { socketFactory },
  });
  await assert.rejects(failing.tasks.list(), expected);
  await assert.rejects(failing.tasks.list(), expected);
  await failing.close();
}
for (const reconnect of [false, true]) {
  let attempts = 0;
  const declined = createClient({
    baseUrl: process.argv[2],
    auth: { onCredentialsExpired: async () => false },
    websocket: {
      reconnect,
      socketFactory: () => {
        attempts++;
        return refused(401);
      },
    },
  });
  try {
    await assert.rejects(declined.tasks.list(), {
      name: "WebSocketConnectError",
      status: 401,
      renewal: "declined",
    });
    assert.equal(attempts, 1);
  } finally {
    await declined.close();
  }
}
for (const status of [401, undefined]) {
  for (const rejected of [true, false]) {
    const cause = rejected
      ? new ApiError("Denied", { status: 401 })
      : new TypeError("Offline");
    const confirmations = [];
    const closed = Promise.withResolvers();
    const failing = createClient({
      baseUrl: process.argv[2],
      auth: {
        onCredentialsExpired({ confirmed }) {
          confirmations.push(confirmed);
          throw cause;
        },
      },
      websocket: {
        reconnect: true,
        socketFactory: () => refused(status),
        onStateChange: (_, state, error) => {
          if (state === "closed") closed.resolve(error);
        },
      },
    });
    try {
      const error = await failing.tasks.list().catch((error) => error);
      assert.ok(error instanceof WebSocketConnectError);
      assert.ok(error instanceof TransportError);
      assert.equal(error, await closed.promise);
      assert.equal(error.cause, cause);
      assert.equal(error.renewal, rejected ? "rejected" : "failed");
      assert.equal(error.status, rejected ? 401 : undefined);
      assert.equal(error.code, rejected ? "http_401" : "credentials_renewal_failed");
      assert.deepEqual(confirmations, [status === 401]);
    } finally {
      await failing.close();
    }
  }
}
const stalled = createClient({
  baseUrl: process.argv[2],
  auth: {
    renewalTimeoutMs: 20,
    onCredentialsExpired: () => new Promise(() => {}),
  },
  websocket: { socketFactory: () => refused() },
});
try {
  await assert.rejects(stalled.tasks.list(), (error) => {
    assert.ok(error instanceof WebSocketConnectError);
    assert.equal(error.renewal, "failed");
    assert.equal(error.code, "credentials_renewal_timeout");
    assert.ok(error.cause instanceof TransportError);
    assert.equal(error.cause.code, error.code);
    return true;
  });
} finally {
  await stalled.close();
}

const expired = Promise.withResolvers();
const connections = [];
let declines = 0;
const session = createClient({
  baseUrl: process.argv[2],
  auth: {
    onCredentialsExpired() {
      declines++;
      return false;
    },
  },
  websocket: {
    reconnect: false,
    socketFactory: (url, protocols) => {
      const socket = new WebSocket(url, protocols);
      connections.push(socket);
      return socket;
    },
    onStateChange: (_, state) => {
      if (state === "reconnecting") expired.resolve();
    },
  },
});
try {
  await session.tasks.list();
  connections[0].dispatchEvent(
    Object.assign(new Event("close"), {
      code: 1008,
      reason: "credentials_expired",
    }),
  );
  await expired.promise;
  await assert.rejects(session.tasks.list(), {
    name: "WebSocketConnectionLostError",
    renewal: "declined",
    closeCode: 1008,
    reason: "credentials_expired",
  });
  assert.equal(declines, 1);
  assert.equal(connections.length, 1);
} finally {
  for (const socket of connections) socket.close();
  await session.close();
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

// Polling during an outage renews once, not once per call.
let handshakes = 0;
let down = true;
const confirmations = [];
const polling = createClient({
  baseUrl: process.argv[2],
  auth: {
    onCredentialsExpired: ({ confirmed }) => void confirmations.push(confirmed),
  },
  websocket: {
    socketFactory: (url, protocols) => {
      handshakes++;
      return down ? refused() : new WebSocket(url, protocols);
    },
  },
});
try {
  for (let call = 0; call < 5; call++) {
    await assert.rejects(polling.tasks.list(), { name: "WebSocketConnectError" });
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
  assert.deepEqual(confirmations, [false]);
  assert.equal(handshakes, 6);
  down = false;
  await polling.tasks.list();
  assert.equal(handshakes, 7);
} finally {
  await polling.close();
}
