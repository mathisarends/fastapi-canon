import assert from "node:assert/strict";
import { createClient } from "./dist/index.js";

const paths = [];
const api = createClient({
  baseUrl: "https://example.test/gateway/",
  auth: {
    getCredentials({ transport, url }) {
      assert.equal(transport, "webrtc");
      paths.push(url.href);
      return new Promise(() => {});
    },
  },
});
const first = new AbortController();
const video = api.sessions.video(
  { session_id: "room ?#" },
  { signal: first.signal },
);
const camera = api.cameras.watch({ camera_id: 42 });
const audio = api.cameras.listen({ timeoutMs: 15 });
first.abort();
await assert.rejects(video, { name: "AbortError" });
await assert.rejects(audio, { name: "TimeoutError" });
await assert.rejects(api.sessions.video({ session_id: ".." }), TypeError);
await api.close();
await assert.rejects(camera, { name: "AbortError" });
assert.deepEqual(paths, [
  "wss://example.test/gateway/api/v1/sessions/room%20%3F%23/video",
  "wss://example.test/gateway/api/v1/cameras/42",
  "wss://example.test/gateway/api/v1/radio",
]);
