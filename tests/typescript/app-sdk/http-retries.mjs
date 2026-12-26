import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer } from "node:http";
import {
  createClient,
  HttpError,
  ProblemError,
  ProtocolError,
  TransportError,
} from "@example/api";

const input = { taskId: 1, body: "new" };
const bodies = [];
const server = createServer(async (req, res) => {
  let body = "";
  for await (const chunk of req) body += chunk;
  bodies.push(body);
  if (bodies.length !== 2) return req.socket.destroy();
  res.writeHead(200, { "content-type": "application/json" });
  res.end(body);
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const baseUrl = "http://127.0.0.1:" + server.address().port;
const client = createClient({ baseUrl, retryAttempts: 2 });
const defaults = createClient({ baseUrl });
try {
  assert.equal(await client.tasks.rename(input), "new");
  assert.deepEqual(bodies, ['"new"', '"new"']);
  await assert.rejects(defaults.tasks.rename(input), TransportError);
  assert.equal(bodies.length, 3);
  await assert.rejects(
    client.tasks.create({ body: "create" }, { idempotent: true }),
    TransportError,
  );
  assert.deepEqual(bodies.slice(3), ['"create"']);
  await assert.rejects(
    client.tasks.rename(input),
    (error) =>
      error instanceof TransportError && error.cause instanceof TypeError,
  );
  assert.equal(bodies.length, 7);
} finally {
  await defaults.close();
  await client.close();
  server.closeAllConnections();
  server.close();
}

for (const retryAttempts of [-1, 0.5, Infinity, true])
  assert.throws(() => createClient({ baseUrl, retryAttempts }), RangeError);

const offline = new TypeError("Failed to fetch");
const controller = new AbortController();
const problem = { type: "urn:busy", title: "Busy", code: "busy" };
const replies = [
  new Response(null, { status: 503 }),
  Response.json(problem, {
    status: 409,
    headers: { "content-type": "application/problem+json" },
  }),
  new Response("{", { headers: { "content-type": "application/json" } }),
  new Response(
    new ReadableStream({
      start(stream) {
        stream.error(offline);
      },
    }),
    { headers: { "content-type": "application/json" } },
  ),
];
let sends = 0;
const api = createClient({
  baseUrl,
  retryAttempts: 2,
  async fetch(_url, init) {
    sends++;
    if (replies.length) return replies.shift();
    if (init.body instanceof ReadableStream) throw offline;
    controller.abort();
    throw offline;
  },
});
for (const error of [HttpError, ProblemError, ProtocolError, TransportError])
  await assert.rejects(api.tasks.rename(input), error);
assert.equal(sends, 4);
await assert.rejects(
  api.tasks.upload({ taskId: 1, body: new ReadableStream() }),
  TransportError,
);
assert.equal(sends, 5);
await assert.rejects(api.tasks.rename(input, { signal: controller.signal }), {
  name: "AbortError",
});
await assert.rejects(api.tasks.rename(input, { signal: controller.signal }), {
  name: "AbortError",
});
assert.equal(sends, 6);
await api.close();

const methods = [];
let renewals = 0;
const session = createClient({
  baseUrl,
  retryAttempts: 1,
  auth: {
    onCredentialsExpired() {
      renewals++;
    },
  },
  async fetch(_url, init) {
    methods.push(init.method);
    if ([1, 3].includes(methods.length)) throw offline;
    return new Response(null, { status: 401 });
  },
});
await assert.rejects(
  session.tasks.read({ taskId: 1 }),
  (error) => error instanceof TransportError && error.cause === offline,
);
assert.deepEqual(methods, ["GET", "GET", "GET"]);
await assert.rejects(session.tasks.rename(input), HttpError);
assert.deepEqual(methods, ["GET", "GET", "GET", "PUT"]);
assert.equal(renewals, 2);
await session.close();

let writes = 0;
const explicit = createClient({
  baseUrl,
  retryAttempts: 2,
  auth: {
    onCredentialsExpired() {},
    allowWriteRetry: () => true,
  },
  async fetch() {
    if (++writes === 1) return new Response(null, { status: 401 });
    throw offline;
  },
});
await assert.rejects(explicit.tasks.create({ body: "create" }), TransportError);
assert.equal(writes, 2);
await explicit.close();
