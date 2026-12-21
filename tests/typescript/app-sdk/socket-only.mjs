import assert from "node:assert/strict";
import { createClient } from "./dist/index.js";

const baseUrl = process.argv[2];
const opened = [];
const api = createClient({
  baseUrl,
  rpc: {
    socketFactory() {
      throw new Error("Unexpected RPC connection");
    },
    socketConnectionFactory(url, protocols) {
      opened.push([String(url), protocols]);
      return new WebSocket(url, protocols);
    },
  },
});
assert.deepEqual(opened, []);
const chat = await api.sessions.chat({ room: "lobby" });
assert.deepEqual(opened, [
  [baseUrl.replace("http:", "ws:") + "/sessions/lobby", ["demo.v1"]],
]);
assert.equal(await chat.receive(), "lobby");
await chat.send("hello");
assert.equal(await chat.receive(), "hello");
await chat.close();
await api.close();
