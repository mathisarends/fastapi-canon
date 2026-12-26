import assert from "node:assert/strict";
import { createClient } from "./dist/index.js";

const baseUrl = process.argv[2];
const requested = [];
const api = createClient({
  baseUrl,
  fetch(input, init) {
    requested.push(new URL(input.url ?? input).pathname);
    return fetch(input, init);
  },
});
const task = {
  taskId: 4,
  ratio: 1.5,
  owner: "00000000-0000-0000-0000-000000000007",
  day: "2026-12-25",
  at: "2026-12-25T09:30:00Z",
  mode: "wide open!",
  size: "s",
  label: "a?#b (1)",
};
const details = await api.tasks.details(task);
const frames = await api.tasks.preview(task);
assert.equal(new TextDecoder().decode(await frames.receive()), details);
await frames.close();
const chat = await api.tasks.chat({ ...task, theme: "light" });
assert.equal(await chat.receive(), details);
await chat.close();
assert.equal(
  new URL(api.tasks.chatUrl(task)).pathname,
  requested[0].replace(/details$/, "chat"),
);
assert.throws(() => api.tasks.chatUrl({ ...task, taskId: NaN }), TypeError);
const board = await api.board.connect({ projectId: 7, layout: "grid" });
assert.equal(await board.describe(), "(7, <Layout.GRID: 'grid'>)");
await board.close();
const { owner, at } = task;
const project = await api.projects.connect({ projectId: 42, owner, at });
assert.equal(
  await project.rename({ title: "t" }),
  "43 7 2026-12-25T09:30:00+00:00: t",
);
await project.close();
await api.close();
