import assert from "node:assert/strict";
import { createServer } from "node:http";
import { once } from "node:events";
import {
  ApiError,
  createClient,
  HttpError,
  ProblemError,
  ProtocolError,
  TransportError,
  problemFrom,
} from "@example/api";

let pending;
const started = new Promise((resolve) => {
  pending = resolve;
});
const stalled = Promise.withResolvers();
let deniedWrites = 0;
const server = createServer(async (req, res) => {
  const path = req.url.split("?")[0];
  const send = (status, type, body) => {
    res.writeHead(status, { "content-type": type });
    res.end(body);
  };
  if (req.headers.cookie === "session=expired")
    return send(401, "text/plain", "expired");
  if (req.method === "POST" && req.headers.authorization === "expired") {
    deniedWrites++;
    return send(401, "text/plain", "expired");
  }
  if (path === "/prefix/pending") {
    pending();
    return;
  }
  if (path === "/prefix/redirect") {
    res.writeHead(303, { location: "/unreachable" });
    res.end();
    return;
  }
  if (path === "/prefix/head") return send(200, "application/json");
  if (path.startsWith("/prefix/result/")) {
    switch (path.split("/").pop()) {
      case "disconnect":
        return req.socket.destroy();
      case "cut":
      case "cut-error":
        res.writeHead(path.endsWith("error") ? 503 : 200, {
          "content-type": "application/json",
          "content-length": "100",
        });
        res.write('{"id"');
        return setTimeout(() => req.socket.destroy(), 20);
      case "stalled":
        res.writeHead(200, { "content-type": "application/json" });
        res.write('{"id"');
        return stalled.resolve();
      case "wild":
        return send(201, "image/png", Buffer.from([1, 2]));
      case "text":
        return send(202, "text/plain; charset=utf-8", "hallo");
      case "range":
        return send(206, "application/json", '"partial"');
      case "empty":
        return send(204, "text/plain");
      case "cached":
        return send(304, "text/plain");
      case "broken":
        return send(200, "application/json", "{broken");
      case "wrong-media":
        return send(200, "application/xml", "<surprise/>");
      case "plain-error":
        return send(400, "text/plain", "bad data");
      case "json-error":
        return send(
          409,
          "application/json; charset=utf-8",
          '{"type":"urn:busy","title":"Busy","code":"busy"}',
        );
      case "malformed":
        return send(400, "application/problem+json", '{"code":3}');
      case "problem":
        return send(
          409,
          "application/problem+json",
          JSON.stringify({
            title: "Busy",
            type: "urn:busy",
            code: "busy",
            detail: "Try later",
            retry_after: 8,
          }),
        );
    }
  }
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  const bytes = Buffer.concat(chunks);
  const type = req.headers["content-type"] ?? "";
  let body = bytes.toString();
  if (type.startsWith("multipart/form-data")) {
    const form = await new Response(bytes, {
      headers: { "content-type": type },
    }).formData();
    body = { file: await form.get("file").text(), tag: form.getAll("tag") };
  }
  send(
    200,
    "application/json; charset=utf-8",
    JSON.stringify({
      url: req.url,
      coordinates: { point_x_y: "1,2" },
      id: req.headers["x-id"],
      accept: req.headers.accept,
      base: req.headers["x-app"],
      type,
      body,
      bytes: [...bytes],
    }),
  );
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const baseUrl = "http://127.0.0.1:" + server.address().port + "/prefix/";
globalThis.location = new URL("/app/", baseUrl);
let sessionCookie = "session=expired";
const cookies = createClient({
  baseUrl: "../prefix",
  credentials: "include",
  auth: {
    onCredentialsExpired() {
      sessionCookie = "session=current";
    },
  },
  fetch: (url, init) => {
    assert.equal(init.credentials, "include");
    const headers = new Headers(init.headers);
    headers.set("Cookie", sessionCookie);
    return fetch(url, { ...init, headers });
  },
  headers: { "x-app": "cookie" },
});
assert.equal((await cookies.wire.shared()).base, "cookie");
assert.equal(sessionCookie, "session=current");
await cookies.close();
const api = createClient({
  baseUrl,
  headers: { "x-app": "shared", "x-id": "shared" },
});
try {
  const input = {
    itemId: "a/b ?#%!",
    xId: "a,b",
    ids: ["x&y", "\u00fc"],
    pageSize: 2,
    empty: "",
    body: "search",
  };
  const echo = await api.wire.encode(input, { headers: { "x-app": "local" } });
  assert.equal(
    echo.url,
    "/prefix/path/a%2Fb%20%3F%23%25%21?ids=x%26y&ids=%C3%BC&page_size=2&empty=&body=search",
  );
  assert.equal(echo.id, "a,b");
  assert.equal(echo.accept, "application/json");
  assert.equal(echo.base, "local");
  assert.deepEqual(echo.coordinates, { pointXY: "1,2" });
  const reserved = await api.wire.encode({
    ...input,
    proto: "p",
    _toString: "s",
  });
  const query = new URL(reserved.url, baseUrl).searchParams;
  assert.equal(query.get("__proto__"), "p");
  assert.equal(query.get("to_string"), "s");
  assert.equal((await api.wire.shared()).base, "shared");
  await assert.rejects(
    api.wire.encode({ ...input, itemId: ".." }),
    /Dot segments/,
  );
  await assert.rejects(
    api.wire.encode({ ...input, itemId: undefined }),
    /Missing path/,
  );
  for (const [status, type, run] of [
    [200, "text/plain", (client) => client.wire.shared()],
    [201, "application/json", (client) => client.wire.shared()],
    [201, "application/json", (client) => client.wire.result({ mode: "wild" })],
    [302, "text/plain", (client) => client.wire.redirect()],
    [200, "application/json", (client) => client.wire.head()],
  ]) {
    let cancelled = false;
    const client = createClient({
      baseUrl,
      fetch: async () =>
        new Response(
          new ReadableStream({
            cancel() {
              cancelled = true;
            },
          }),
          { status, headers: { "content-type": type } },
        ),
    });
    try {
      if (status === 200 && type === "application/json") await run(client);
      else await assert.rejects(run(client), ProtocolError);
      assert.equal(cancelled, true);
    } finally {
      await client.close();
    }
  }
  for (const status of [200, 204, 304]) {
    const client = createClient({
      baseUrl,
      fetch: async () => new Response(null, { status }),
    });
    try {
      await assert.rejects(client.wire.shared(), ProtocolError);
    } finally {
      await client.close();
    }
  }
  for (const denied of [true, false]) {
    const attempts = [];
    const client = createClient({
      baseUrl,
      fetch: async (_, { method }) => {
        attempts.push(method);
        if (attempts.length === 1 || (denied && method === "POST"))
          return new Response(null, { status: 401 });
        return Response.json({ base: "ok" });
      },
      auth: {
        async onCredentialsExpired({ client }) {
          await Promise.resolve();
          const renewal = client.wire.body({
            body: { contentType: "text/plain", value: "renew" },
          });
          if (denied) {
            await assert.rejects(renewal, { status: 401 });
            return false;
          }
          await renewal;
        },
      },
    });
    try {
      const first = client.wire.shared({ signal: AbortSignal.timeout(3000) });
      if (denied) await assert.rejects(first, { status: 401 });
      else assert.equal((await first).base, "ok");
      assert.equal((await client.wire.shared()).base, "ok");
      assert.deepEqual(
        attempts,
        denied ? ["GET", "POST", "GET"] : ["GET", "POST", "GET", "GET"],
      );
    } finally {
      await client.close();
    }
  }
  const refreshing = Promise.withResolvers();
  const resume = Promise.withResolvers();
  const renewed = Promise.withResolvers();
  const requests = [];
  const cancellable = createClient({
    baseUrl,
    fetch: async (_, { method }) => {
      requests.push(method);
      if (requests.length === 1) return new Response(null, { status: 401 });
      return Response.json({ base: "ok" });
    },
    auth: {
      async onCredentialsExpired({ client }) {
        refreshing.resolve();
        await resume.promise;
        await client.wire.body({
          body: { contentType: "text/plain", value: "renew" },
        });
        renewed.resolve();
      },
    },
  });
  try {
    const stop = new AbortController();
    const waiting = cancellable.wire.shared({ signal: stop.signal });
    await refreshing.promise;
    stop.abort();
    await assert.rejects(waiting, { name: "AbortError" });
    resume.resolve();
    await renewed.promise;
    assert.equal((await cancellable.wire.shared()).base, "ok");
    assert.deepEqual(requests, ["GET", "POST", "GET"]);
  } finally {
    await cancellable.close();
  }
  let credential = "expired";
  let renewal = "current";
  let allowWrite = false;
  const authenticated = createClient({
    baseUrl,
    auth: {
      getCredentials: () => ({ headers: { authorization: credential } }),
      allowWriteRetry: ({ transport, method, url }) =>
        allowWrite &&
        transport === "http" &&
        method === "POST" &&
        url.pathname === "/prefix/body",
      onCredentialsExpired: () => {
        if (renewal === "failed") throw new Error("refresh failed");
        credential = renewal;
      },
    },
  });
  const misconfigured = createClient({
    baseUrl,
    auth: { getCredentials: () => ({ query: { ticket: "socket" } }) },
  });
  try {
    const post = () =>
      authenticated.wire.body({
        body: { contentType: "text/plain", value: "write" },
      });
    await assert.rejects(
      post(),
      (error) => error instanceof HttpError && error.status === 401 &&
        error.renewal === "renewed" && error.cause === undefined,
    );
    assert.equal(deniedWrites, 1);
    assert.equal(credential, "current");
    credential = "expired";
    renewal = "failed";
    await assert.rejects(
      post(),
      (error) =>
        error instanceof TransportError &&
        error.code === "credentials_renewal_failed" &&
        error.renewal === "failed" &&
        error.cause.message === "refresh failed",
    );
    renewal = "current";
    allowWrite = true;
    credential = "expired";
    assert.equal((await post()).body, "write");
    assert.equal(deniedWrites, 3);
    // A refresh that does not help is reported after one repeat.
    credential = renewal = "expired";
    await assert.rejects(
      post(),
      (error) => error instanceof HttpError && error.status === 401,
    );
    assert.equal(deniedWrites, 5);
    await assert.rejects(
      misconfigured.wire.shared(),
      /http credentials cannot use query/,
    );
  } finally {
    await Promise.all([authenticated.close(), misconfigured.close()]);
  }
  const sent = [];
  const asked = [];
  let reads = 0;
  let cookie = "session=expired";
  const record = (url, init) => {
    sent.push([init.keepalive, init.cache]);
    return fetch(url, init);
  };
  const optional = createClient({ baseUrl, fetch: record });
  let asking = Promise.withResolvers();
  const declining = createClient({
    baseUrl,
    // Holds the second 401 until the first request's renewal is pending.
    fetch: async (url, init) => {
      const response = await fetch(url, init);
      if (response.status === 401 && String(url).endsWith("/head"))
        await asking.promise;
      return response;
    },
    auth: {
      getCredentials: () => {
        reads++;
        return { headers: { cookie } };
      },
      onCredentialsExpired: async ({ url }) => {
        asked.push(url.pathname);
        if (!url.pathname.endsWith("/shared")) return void (cookie = "");
        asking.resolve();
        await new Promise((resolve) => setTimeout(resolve, 200));
        return false;
      },
    },
  });
  try {
    await optional.wire.shared({ keepalive: true, cache: "no-store" });
    await optional.wire.shared();
    assert.deepEqual(sent, [
      [true, "no-store"],
      [undefined, undefined],
    ]);
    await assert.rejects(
      declining.wire.shared(),
      (error) => error instanceof HttpError && error.status === 401,
    );
    assert.deepEqual([reads, asked], [1, ["/prefix/shared"]]);
    // A renewal declined for one request still runs for another that waited on it.
    asking = Promise.withResolvers();
    const [declined, renewed] = await Promise.allSettled([
      declining.wire.shared(),
      declining.wire.head(),
    ]);
    assert.equal(declined.reason?.status, 401);
    assert.equal(declined.reason.renewal, "declined");
    assert.equal(renewed.status, "fulfilled");
    assert.deepEqual(asked.slice(1), ["/prefix/shared", "/prefix/head"]);
  } finally {
    await Promise.all([optional.close(), declining.close()]);
  }
  const body = (contentType, value) =>
    api.wire.body({ body: { contentType, value } });
  assert.equal((await body("application/vnd.test+json", null)).body, "null");
  assert.equal((await body("text/plain", "")).body, "");
  assert.deepEqual(
    (await body("application/octet-stream", new Uint8Array([0, 255, 1]))).bytes,
    [0, 255, 1],
  );
  assert.equal(
    (await body("application/x-www-form-urlencoded", { ids: ["a b", "+"] }))
      .body,
    "ids=a+b&ids=%2B",
  );
  const multipart = await body("multipart/form-data", {
    file: new Blob(["contents"]),
    tag: ["x", "y"],
  });
  assert.match(multipart.type, /^multipart\/form-data; boundary=/);
  assert.deepEqual(multipart.body, { file: "contents", tag: ["x", "y"] });
  const result = (mode) => api.wire.result({ mode });
  assert.deepEqual(
    [...new Uint8Array(await (await result("wild")).arrayBuffer())],
    [1, 2],
  );
  assert.equal(await result("text"), "hallo");
  assert.equal(await result("range"), "partial");
  assert.equal(await result("empty"), undefined);
  assert.equal(await result("cached"), undefined);
  assert.equal(await api.wire.head(), undefined);
  const redirect = await api.wire.redirect();
  assert.equal(redirect.headers.get("location"), "/unreachable");
  assert.equal(redirect.status, 303);
  for (const mode of ["broken", "wrong-media"])
    await assert.rejects(
      result(mode),
      (error) =>
        error instanceof ProtocolError && !(error instanceof TransportError),
    );
  for (const mode of ["disconnect", "cut"])
    await assert.rejects(
      result(mode),
      (error) =>
        error instanceof TransportError &&
        error instanceof ApiError &&
        error.cause instanceof Error,
    );
  await assert.rejects(
    result("cut-error"),
    (error) =>
      error instanceof HttpError &&
      error.status === 503 &&
      error.details === undefined &&
      error.cause instanceof Error,
  );
  const reading = new AbortController();
  const aborted = assert.rejects(
    api.wire.result({ mode: "stalled" }, { signal: reading.signal }),
    { name: "AbortError" },
  );
  await stalled.promise;
  setTimeout(() => reading.abort(), 20);
  await aborted;
  await assert.rejects(
    result("plain-error"),
    (error) =>
      error instanceof HttpError &&
      error instanceof ApiError &&
      !(error instanceof TransportError) &&
      error.details === "bad data",
  );
  await assert.rejects(
    result("malformed"),
    (error) => error instanceof ProtocolError && error.status === 400 && problemFrom(error) === null,
  );
  await assert.rejects(result("json-error"), (error) => {
    assert.ok(error instanceof HttpError);
    assert.equal(error.status, 409);
    assert.deepEqual(error.details, {
      type: "urn:busy",
      title: "Busy",
      code: "busy",
    });
    return true;
  });
  await assert.rejects(result("problem"), (error) => {
    assert.ok(error instanceof ProblemError);
    assert.deepEqual(problemFrom(error), {
      type: "urn:busy",
      title: "Busy",
      code: "busy",
      detail: "Try later",
      retry_after: 8,
      status: 409,
    });
    return true;
  });
  const controller = new AbortController();
  controller.abort();
  await assert.rejects(api.wire.shared({ signal: controller.signal }), {
    name: "AbortError",
  });
  const waiting = assert.rejects(api.wire.pending(), { name: "AbortError" });
  await started;
  await api.close();
  await waiting;
} finally {
  await api.close();
  server.closeAllConnections();
  await new Promise((resolve) => server.close(resolve));
}
