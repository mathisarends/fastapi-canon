import assert from "node:assert/strict";
import { createClient } from "./dist/index.js";

for (const [scheme, expected] of [
  ["https", "wss"],
  ["wss", "wss"],
  ["http", "ws"],
  ["ws", "ws"],
]) {
  const stop = new AbortController();
  let endpoint;
  const api = createClient({
    baseUrl: `${scheme}://example.test/gateway/`,
    auth: {
      getCredentials({ url }) {
        endpoint = url.href;
        stop.abort();
        return {};
      },
    },
  });
  await assert.rejects(api.cameras.listen({ signal: stop.signal }), {
    name: "AbortError",
  });
  await api.close();
  assert.equal(endpoint, `${expected}://example.test/gateway/api/v1/radio`);
}

const invalid = createClient({ baseUrl: "ftp://example.test" });
await assert.rejects(invalid.cameras.listen(), /HTTP or WebSocket base URL/);
await invalid.close();
