import assert from "node:assert/strict";
import { createClient } from "./dist/index.js";

const api = createClient({ baseUrl: process.argv[2] });
const controller = new AbortController();
const greetings = [];
const session = await api.rooms.join(
  { room: "lobby?#1" },
  {
    signal: controller.signal,
    onGreeting: (room) => greetings.push(room),
  },
);
assert.deepEqual(greetings, ["lobby?#1"]);
await session.send({ answer: "hello" });
assert.deepEqual(await session.receive(), { room: "hello" });
const pending = assert.rejects(session.receive());
controller.abort();
await pending;
await api.close();
