import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer } from "node:http";
import { createClient, HttpTimeoutError, TransportError } from "@example/api";

const server = createServer((req, res) => {
  res.writeHead(200, { "content-type": "application/json" });
  if (req.url === "/shared") setTimeout(() => res.end('{"base":"ok"}'), 100);
  else res.write('{"base"');
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const baseUrl = "http://127.0.0.1:" + server.address().port;
const timedOut = (timeoutMs) => (error) => {
  assert.ok(error instanceof HttpTimeoutError);
  assert.ok(error instanceof TransportError);
  assert.equal(error.name, "HttpTimeoutError");
  assert.equal(error.code, "request_timeout");
  assert.equal(error.timeoutMs, timeoutMs);
  return true;
};
const api = createClient({ baseUrl, timeoutMs: 20 });
const unlimited = createClient({ baseUrl });
const renewing = createClient({
  baseUrl,
  timeoutMs: 20,
  auth: { onCredentialsExpired: () => new Promise(() => {}) },
  fetch: async () => new Response(null, { status: 401 }),
});
try {
  await assert.rejects(api.wire.shared(), timedOut(20));
  for (const timeoutMs of [5_000, null])
    assert.equal((await api.wire.shared({ timeoutMs })).base, "ok");
  // The limit covers the body and the wait for new credentials.
  await assert.rejects(unlimited.wire.pending({ timeoutMs: 50 }), timedOut(50));
  await assert.rejects(renewing.wire.shared(), timedOut(20));
  const controller = new AbortController();
  const call = unlimited.wire.pending({
    timeoutMs: 5_000,
    signal: controller.signal,
  });
  controller.abort();
  await assert.rejects(call, { name: "AbortError" });
  await assert.rejects(unlimited.wire.shared({ timeoutMs: 0 }), RangeError);
  for (const timeoutMs of [0, NaN, 2 ** 31])
    assert.throws(() => createClient({ baseUrl, timeoutMs }), RangeError);
} finally {
  await Promise.all([api.close(), unlimited.close(), renewing.close()]);
  server.closeAllConnections();
  server.close();
}
