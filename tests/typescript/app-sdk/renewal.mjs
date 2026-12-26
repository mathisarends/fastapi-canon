import assert from "node:assert/strict";
import { mock } from "node:test";
import { createClient, HttpError, TransportError } from "@example/api";

const write = { body: { contentType: "text/plain", value: "data" } };

/** A cookie session that only a POST to /body renews. */
function application(onCredentialsExpired, { refreshStatus = 200 } = {}) {
  const sent = [];
  let current = false;
  let running = 0;
  let renewals = 0;
  const started = Promise.withResolvers();
  const api = createClient({
    baseUrl: "https://example.test",
    credentials: "include",
    auth: {
      async onCredentialsExpired(context) {
        assert.equal(++running, 1);
        renewals++;
        started.resolve();
        try {
          return await onCredentialsExpired(context, api);
        } finally {
          running--;
        }
      },
    },
    async fetch(url, { method, body, signal }) {
      signal.throwIfAborted();
      const refresh = body === "renew";
      sent.push(refresh ? "refresh" : `${method} ${url.pathname}`);
      if (refresh && refreshStatus === 200) current = true;
      return current
        ? Response.json({ base: "ok" })
        : new Response(null, { status: 401 });
    },
  });
  return { api, sent, started: started.promise, renewals: () => renewals };
}
const refresh = (client, options) =>
  client.wire.body(
    { body: { contentType: "text/plain", value: "renew" } },
    options,
  );
const unauthorized = (check = () => {}) => (error) => {
  assert.ok(error instanceof HttpError);
  assert.equal(error.status, 401);
  check(error.cause);
  return true;
};

// Reads and writes that start during a renewal are sent once, after it.
{
  const app = application(async ({ client, signal }) => {
    await new Promise((resolve) => setTimeout(resolve, 30));
    await refresh(client, { signal });
    return true;
  });
  const first = app.api.wire.shared();
  await app.started;
  await new Promise((resolve) => setTimeout(resolve, 10));
  const late = [app.api.wire.encode({ itemId: "1", xId: "a" }), app.api.wire.body(write)];
  for (const { base } of await Promise.all([first, ...late]))
    assert.equal(base, "ok");
  assert.deepEqual(app.sent.slice(0, 2), ["GET /shared", "refresh"]);
  assert.deepEqual(app.sent.slice(2).sort(), [
    "GET /path/1",
    "GET /shared",
    "POST /body",
  ]);
  assert.equal(app.renewals(), 1);
  await app.api.close();
}

// A failed renewal decides every request that waited for it.
{
  const failure = new Error("refresh failed");
  const resume = Promise.withResolvers();
  const app = application(async () => {
    await resume.promise;
    throw failure;
  });
  const calls = [app.api.wire.shared()];
  await app.started;
  calls.push(app.api.wire.shared(), app.api.wire.body(write));
  const settled = Promise.all(
    calls.map((call) =>
      assert.rejects(call, unauthorized((cause) => assert.equal(cause, failure))),
    ),
  );
  resume.resolve();
  await settled;
  assert.equal(app.renewals(), 1);
  await app.api.close();
}

// The renewal's own 401 is final, and declining keeps every original 401.
{
  const app = application(
    async ({ client }) => {
      await assert.rejects(refresh(client), unauthorized());
      return false;
    },
    { refreshStatus: 401 },
  );
  const first = app.api.wire.shared();
  await app.started;
  await Promise.all(
    [first, app.api.wire.shared()].map((call) =>
      assert.rejects(call, unauthorized()),
    ),
  );
  await app.api.close();
}

// Calling the outer client from the callback fails instead of deadlocking.
{
  const app = application((context, api) => refresh(api, { signal: context.signal }));
  await assert.rejects(
    app.api.wire.shared(),
    unauthorized((cause) => {
      assert.ok(cause instanceof TypeError);
      assert.match(cause.message, /call the client it receives/);
    }),
  );
  await app.api.close();
}
{
  mock.timers.enable({ apis: ["setTimeout"] });
  const app = application((_, api) => refresh(api));
  const call = assert.rejects(
    app.api.wire.shared(),
    unauthorized((cause) => {
      assert.ok(cause instanceof TransportError);
      assert.equal(cause.code, "credentials_renewal_timeout");
    }),
  );
  await app.started;
  await new Promise((resolve) => setImmediate(resolve));
  mock.timers.tick(30_000);
  await call;
  mock.timers.reset();
  await app.api.close();
}

// Closing the client ends the calls of a running renewal.
{
  const nested = Promise.withResolvers();
  const api = createClient({
    baseUrl: "https://example.test",
    auth: {
      async onCredentialsExpired({ client }) {
        const call = client.wire.pending();
        nested.resolve(call);
        await call;
      },
    },
    fetch: (url, { signal }) =>
      url.pathname === "/shared"
        ? Promise.resolve(new Response(null, { status: 401 }))
        : new Promise((_, reject) =>
            signal.addEventListener("abort", () => reject(signal.reason)),
          ),
  });
  const call = assert.rejects(api.wire.shared(), { name: "AbortError" });
  const pending = nested.promise.then((value) => value);
  const ended = assert.rejects(pending, { name: "AbortError" });
  await new Promise((resolve) => setTimeout(resolve, 10));
  await api.close();
  await Promise.all([call, ended]);
}
