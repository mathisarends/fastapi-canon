import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer } from "node:http";
import { createClient, HttpTimeoutError, ProtocolError } from "@example/api";

const requests = [];
const pending = new Map();
const problem = {
  type: "urn:fastapi-canon:problem/recording_missing",
  title: "Recording missing",
  status: 404,
  code: "recording_missing",
};
const server = createServer((req, res) => {
  const id = req.url.split("/").at(-1);
  requests.push(id);
  if (id === "silent") return;
  if (id === "missing") {
    res.writeHead(404, { "content-type": "application/problem+json" });
    return res.end(JSON.stringify(problem));
  }
  if (id === "expired" && !req.headers.authorization) {
    res.writeHead(401);
    return res.end();
  }
  res.writeHead(200, {
    "content-type": id === "page" ? "text/html" : "video/mp4",
    "content-disposition": `attachment; filename="${id}.mp4"`,
  });
  res.write("first");
  pending.set(id, res);
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const baseUrl = "http://127.0.0.1:" + server.address().port;

/** Opens a download and reads the chunk that arrives before the server waits. */
async function open(api, recordingId, options) {
  const response = await api.recordings.download.stream(
    { recordingId },
    options,
  );
  const reader = response.body.getReader();
  const { value } = await reader.read();
  assert.equal(new TextDecoder().decode(value), "first");
  return { response, reader };
}

let token;
const api = createClient({
  baseUrl,
  retryAttempts: 2,
  auth: {
    getCredentials: () => (token ? { headers: { authorization: token } } : {}),
    onCredentialsExpired() {
      token = "renewed";
    },
  },
});
const closing = createClient({ baseUrl });
try {
  const { response, reader } = await open(api, "expired", { timeoutMs: 500 });
  assert.equal(
    response.headers.get("content-disposition"),
    'attachment; filename="expired.mp4"',
  );
  // The limit covers opening only.
  await new Promise((resolve) => setTimeout(resolve, 600));
  pending.get("expired").end("last");
  const { value } = await reader.read();
  assert.equal(new TextDecoder().decode(value), "last");
  assert.equal((await reader.read()).done, true);
  assert.deepEqual(requests.splice(0), ["expired", "expired"]);

  await assert.rejects(
    open(api, "silent", { timeoutMs: 50 }),
    HttpTimeoutError,
  );

  const controller = new AbortController();
  const cancelled = await open(api, "cancelled", { signal: controller.signal });
  const disconnected = once(pending.get("cancelled"), "close");
  controller.abort();
  await assert.rejects(cancelled.reader.read(), { name: "AbortError" });
  await disconnected;

  const closed = await open(closing, "closed");
  await closing.close();
  await assert.rejects(closed.reader.read());

  requests.length = 0;
  const broken = await open(api, "broken");
  pending.get("broken").destroy();
  await assert.rejects(broken.reader.read(), TypeError);
  assert.deepEqual(requests, ["broken"]);

  await assert.rejects(open(api, "missing"), (error) => {
    const found = api.recordings.download.problemFrom(error);
    assert.equal(found?.code, "recording_missing");
    return true;
  });
  await assert.rejects(open(api, "page"), ProtocolError);

  const buffered = api.recordings.download({ recordingId: "buffered" });
  while (!pending.has("buffered"))
    await new Promise((resolve) => setImmediate(resolve));
  pending.get("buffered").end("last");
  const blob = await buffered;
  assert.ok(blob instanceof Blob);
  assert.equal(await blob.text(), "firstlast");
  await assert.rejects(
    api.recordings.download({ recordingId: "endless" }, { timeoutMs: 50 }),
    HttpTimeoutError,
  );
} finally {
  await api.close();
  server.closeAllConnections();
  server.close();
}
