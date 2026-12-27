import assert from "node:assert/strict";
import { createClient } from "@example/api";
import { TaskId, TeamKey, TraceId, UserId } from "@example/api/tasks";

for (const value of [
  undefined,
  null,
  false,
  {},
  [],
  "",
  " ",
  " 1",
  "01",
  "1.0",
  "1e2",
  "0x10",
  "42x",
  "9007199254740992",
  1.1,
  Infinity,
  NaN,
  Number.MAX_SAFE_INTEGER + 1,
]) {
  assert.throws(() => TaskId.parse(value), TypeError);
}
assert.equal(TaskId.parse("-12"), -12);
assert.equal(TaskId.parse(0), 0);
assert.equal(TeamKey.parse(" a "), " a ");
assert.throws(() => TeamKey.parse(" "), TypeError);
assert.throws(() => TeamKey.parse(42), TypeError);
assert.throws(() => TraceId.parse("bad"), TypeError);
const trace = "4b886cb2-ec03-47da-9c60-29608ec166bd";
const requests = [];
await using api = createClient({
  baseUrl: process.argv[2],
  fetch(url, init) {
    requests.push({ url: new URL(url), init });
    return fetch(url, init);
  },
});
const task = await api.tasks.get({
  taskId: TaskId.parse("42"),
  ownerId: UserId.parse("9"),
  group: TeamKey.parse("a & b"),
  traceId: TraceId.parse(trace),
});
assert.equal(requests[0].url.pathname, "/tasks/42");
assert.equal(requests[0].url.searchParams.get("owner_id"), "9");
assert.equal(requests[0].url.searchParams.get("group"), "a & b");
assert.equal(new Headers(requests[0].init.headers).get("trace-id"), trace);
assert.equal(task.id, 42);
assert.equal(task.ownerId, 9);
assert.deepEqual(await api.tasks.save({ body: task }), task);
assert.deepEqual(JSON.parse(requests[1].init.body), {
  id: 42,
  owner_id: 9,
  owner: { id: 9 },
  priority_id: 1,
  related: [42, null],
  teams: { primary: "a & b" },
  parent: null,
});
const link = await api.tasks.link({
  body: { taskId: task.id, owners: [task.ownerId, null] },
});
assert.deepEqual(JSON.parse(requests[2].init.body), {
  task_id: 42,
  owners: [9, null],
});
const selected = await api.tasks.select({ taskId: link.taskId });
assert.equal(selected, 42);
assert.equal(await api.tasks.follow({ link }), 42);
assert.deepEqual(await api.tasks.owners(), [7, null]);
await using changes = await api.tasks.changes({ taskId: selected });
assert.equal((await changes.next()).value, 42);
await using watch = await api.tasks.watch({ taskId: selected });
await watch.send(link);
assert.deepEqual(await watch.receive(), { id: 9 });
await using echo = await api.tasks.echo();
await echo.send(selected);
assert.equal(await echo.receive(), 42);
