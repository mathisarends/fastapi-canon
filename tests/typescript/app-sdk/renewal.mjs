import assert from "node:assert/strict";
import { test } from "node:test";
import { createClient, HttpError, TransportError } from "@example/api";

const write = { body: { contentType: "text/plain", value: "data" } };

/** A cookie session that only a POST to /body renews. */
function application(onCredentialsExpired, { refreshStatus = 200, ...auth } = {}) {
  const sent = [];
  let current = false;
  let running = 0;
  let renewals = 0;
  const started = Promise.withResolvers();
  const api = createClient({
    baseUrl: "https://example.test",
    credentials: "include",
    auth: {
      ...auth,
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
      if (refresh && !current) return new Response(null, { status: refreshStatus });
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
/** Lets every call run until it waits for something the test controls. */
const settle = () => new Promise((resolve) => setImmediate(resolve));
const expired = (limit) => (error) => {
  assert.ok(error instanceof TransportError);
  assert.equal(error.code, "credentials_renewal_timeout");
  assert.equal(error.renewal, "failed");
  assert.match(error.message, new RegExp(`${limit} ms`));
  return true;
};
const unauthorized = (renewal) => (error) => {
  assert.ok(error instanceof HttpError);
  assert.equal(error.status, 401);
  assert.equal(error.renewal, renewal);
  if (renewal === "rejected") assert.equal(error.cause.status, 401);
  else assert.equal(error.cause, undefined);
  return true;
};
const failed = (check) => (error) => {
  assert.ok(error instanceof TransportError);
  assert.equal(error.code, "credentials_renewal_failed");
  assert.equal(error.renewal, "failed");
  assert.equal(error.status, undefined);
  check(error.cause);
  return true;
};

test("reads and writes that start during a renewal are sent once, after it", async () => {
  const release = Promise.withResolvers();
  const app = application(async ({ client, signal }) => {
    await release.promise;
    await refresh(client, { signal });
    return true;
  });
  const first = app.api.wire.shared();
  await app.started;
  const late = [app.api.wire.encode({ itemId: "1", xId: "a" }), app.api.wire.body(write)];
  await settle();
  assert.deepEqual(app.sent, ["GET /shared"]);
  release.resolve();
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
});

test("a renewal denied with 401 decides every request that waited for it", async () => {
  const resume = Promise.withResolvers();
  const app = application(
    async ({ client }) => {
      await resume.promise;
      await refresh(client);
    },
    { refreshStatus: 401 },
  );
  const calls = [app.api.wire.shared()];
  await app.started;
  calls.push(app.api.wire.shared(), app.api.wire.body(write));
  const settled = Promise.all(
    calls.map((call) => assert.rejects(call, unauthorized("rejected"))),
  );
  resume.resolve();
  await settled;
  assert.equal(app.renewals(), 1);
  assert.equal(app.sent.filter((entry) => entry === "refresh").length, 1);
  await app.api.close();
});

test("a 503 fails concurrent reads and writes without sending late requests", async () => {
  const resume = Promise.withResolvers();
  const app = application(async ({ client }) => {
    await resume.promise;
    await refresh(client);
  }, { refreshStatus: 503 });
  const calls = [app.api.wire.shared(), app.api.wire.body(write)];
  await app.started;
  calls.push(app.api.wire.shared(), app.api.wire.body(write));
  await settle();
  const causes = new Set();
  const results = Promise.all(calls.map((call) =>
    assert.rejects(call, failed((cause) => {
      assert.ok(cause instanceof HttpError);
      assert.equal(cause.status, 503);
      causes.add(cause);
    })),
  ));
  resume.resolve();
  await results;
  assert.equal(causes.size, 1);
  assert.equal(app.renewals(), 1);
  assert.deepEqual(app.sent, ["GET /shared", "POST /body", "refresh"]);
  await app.api.close();
});

test("the renewal's own 401 is final, and declining keeps every original 401", async () => {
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
      assert.rejects(call, unauthorized("declined")),
    ),
  );
  await app.api.close();
});

for (const [name, callback] of [
  ["synchronously", (_, api) => refresh(api)],
  [
    "with the renewal's signal",
    async ({ signal }, api) => {
      await Promise.resolve();
      await refresh(api, { signal });
    },
  ],
])
  test(`calling the outer client ${name} fails at once`, async () => {
    const app = application(callback);
    await assert.rejects(
      app.api.wire.shared(),
      failed((cause) => {
        assert.ok(cause instanceof TypeError);
        assert.match(cause.message, /call the client it receives/);
      }),
    );
    await app.api.close();
  });

for (const [options, limit] of [
  [{}, 30_000],
  [{ renewalTimeoutMs: 5_000 }, 5_000],
])
  test(`calling the outer client later ends after ${limit} ms`, async ({ mock }) => {
    mock.timers.enable({ apis: ["setTimeout"] });
    const app = application(async (_, api) => {
      await Promise.resolve();
      await refresh(api);
    }, options);
    const call = assert.rejects(app.api.wire.shared(), expired(limit));
    await app.started;
    await settle();
    mock.timers.tick(limit);
    await call;
    assert.deepEqual(app.sent, ["GET /shared"]);
    await app.api.close();
  });

test("an unfinished renewal fails every waiting call and allows the next one", async ({ mock }) => {
  mock.timers.enable({ apis: ["setTimeout"] });
  const signals = [];
  const started = Promise.withResolvers();
  let current = false;
  const api = createClient({
    baseUrl: "https://example.test",
    auth: {
      async onCredentialsExpired({ signal }) {
        signals.push(signal);
        started.resolve();
        if (signals.length === 1) await new Promise(() => {});
        current = true;
      },
    },
    fetch: async () =>
      current
        ? Response.json({ base: "ok" })
        : new Response(null, { status: 401 }),
  });
  const calls = [api.wire.shared(), api.wire.shared()];
  await started.promise;
  await settle();
  calls.push(api.wire.shared(), api.wire.body(write));
  const outcomes = calls.map(() => "pending");
  calls.forEach((call, index) =>
    call.then(
      () => (outcomes[index] = "fulfilled"),
      (error) => (outcomes[index] = error),
    ),
  );
  await settle();
  mock.timers.tick(30_001);
  await settle();
  for (const outcome of outcomes) expired(30_000)(outcome);
  assert.equal(signals[0].aborted, true);
  assert.equal((await api.wire.shared()).base, "ok");
  assert.equal(signals.length, 2);
  await api.close();
});

test("credentials read before a renewal finished are read again", async () => {
  let token = "old";
  const reading = Promise.withResolvers();
  const release = Promise.withResolvers();
  const sent = [];
  let held = false;
  const api = createClient({
    baseUrl: "https://example.test",
    auth: {
      async getCredentials({ url }) {
        const authorization = token;
        if (url.pathname === "/body" && !held) {
          held = true;
          reading.resolve();
          await release.promise;
        }
        return { headers: { authorization } };
      },
      onCredentialsExpired: () => void (token = "new"),
    },
    fetch: async (_, { method, headers }) => {
      const authorization = headers.get("authorization");
      sent.push(`${method} ${authorization}`);
      return authorization === "new"
        ? Response.json({ base: "ok" })
        : new Response(null, { status: 401 });
    },
  });
  const late = api.wire.body(write);
  await reading.promise;
  assert.equal((await api.wire.shared()).base, "ok");
  release.resolve();
  assert.equal((await late).base, "ok");
  assert.deepEqual(sent, ["GET old", "GET new", "POST new"]);
  await api.close();
});

test("without a limit, calls wait as long as the user needs to sign in", async ({ mock }) => {
  mock.timers.enable({ apis: ["setTimeout"] });
  const signedIn = Promise.withResolvers();
  const app = application(
    async ({ client }) => {
      await signedIn.promise;
      await refresh(client);
    },
    { renewalTimeoutMs: null },
  );
  const first = app.api.wire.shared();
  await app.started;
  const late = app.api.wire.shared();
  mock.timers.tick(600_000);
  signedIn.resolve();
  for (const { base } of await Promise.all([first, late]))
    assert.equal(base, "ok");
  await app.api.close();
});

test("invalid limits are rejected", () => {
  for (const renewalTimeoutMs of [0, NaN, 2 ** 31])
    assert.throws(() => application(() => {}, { renewalTimeoutMs }), RangeError);
});

test("closing the client ends the calls of a running renewal", async () => {
  const nested = Promise.withResolvers();
  const started = Promise.withResolvers();
  const api = createClient({
    baseUrl: "https://example.test",
    auth: {
      async onCredentialsExpired({ client }) {
        const call = client.wire.pending();
        nested.resolve(call);
        started.resolve();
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
  await started.promise;
  await api.close();
  await Promise.all([call, ended]);
});
