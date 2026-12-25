import assert from "node:assert/strict";
import { createClient } from "./dist/index.js";

const baseUrl = process.argv[2];
const host = new URL(baseUrl).host;
const api = createClient({ baseUrl, websocket: { reconnect: true } });

assert.equal(await api.projects.ping(), "pong");
await assert.rejects(api.projects.connect(), /project_id/);
await assert.rejects(api.projects.connect({}), /project_id/);
await assert.rejects(api.status.ready(), /host/);
await assert.rejects(api.status.ready(), /host/);

const first = await api.projects.connect({ projectId: "42" });
const second = await api.projects.connect({ projectId: "a?x=1#ü %" });
const tasks = await api.tasks.connect({ projectId: "7" });
assert.equal(await first.rename({ title: "t" }), "42: t");
assert.equal(await second.rename({ title: "t" }), "a?x=1#ü %: t");
assert.equal(await second.members.count(), "a?x=1#ü %: 3");
assert.equal(await tasks.create(), "7: created");
for await (const title of await first.titles())
  assert.equal(title, "42: first");
await Promise.all([first.close(), second.close(), tasks.close()]);
await assert.rejects(api.projects.connect({ projectId: "a/b" }), {
  name: "WebSocketConnectError",
});

for await (const frame of await api.projects.preview({ projectId: "2" }))
  assert.equal(Buffer.from(frame).toString(), "2");
const chat = await api.projects.chat({ projectId: "3" });
assert.equal(await chat.receive(), "3");
assert.equal(
  api.projects.chatUrl({ projectId: "4" }),
  `ws://${host}/projects/4/chat`,
);
assert.equal(await api.projects.ping(), "pong");
await api.close();

const configured = createClient({ baseUrl, websocket: { host } });
assert.equal(await configured.status.ready(), "ready");
await configured.close();
