import assert from "node:assert/strict";
import {
  createClient,
  ProblemError,
  problemFrom,
  TransportError,
} from "@example/api";

await using api = createClient({
  baseUrl: process.argv[2],
  auth: {
    getCredentials: ({ transport }) =>
      transport === "websocket" ? { query: { ticket: "test" } } : {},
  },
});
const { get, delete: remove, changes } = api.tasks;
const headers = { authorization: "test" };
for (const [code, status] of [
  ["validation_error", 422],
  ["internal_error", 500],
]) {
  const error = new ProblemError({
    type: "urn:fastapi-canon:problem/" + code,
    title: "Failure",
    code,
    status,
    issues: [],
  });
  assert.equal(get.problemFrom(error), null);
  assert.equal(problemFrom(error)?.code, code);
}
await assert.rejects(get({ taskId: 1 }), (error) => {
  assert.equal(get.problemFrom(error)?.code, "login_required");
  assert.equal(problemFrom(error, "login_required")?.status, 401);
  return true;
});
await assert.rejects(get({ taskId: 42 }, { headers }), (error) => {
  const p = get.problemFrom(error);
  assert.equal(p.taskId, 42);
  assert.deepEqual(api.history.problemFrom(error), p);
  assert.equal(api.health.problemFrom(error), null);
  assert.equal(changes.problemFrom(error), null);
  for (const other of [
    { ...p, type: "urn:another-service" },
    { ...p, status: 410 },
    { ...p, code: "unknown" },
    { type: p.type, code: p.code, title: p.title, status: 404 },
  ])
    assert.equal(get.problemFrom(new ProblemError(other)), null);
  assert.equal(
    problemFrom(new ProblemError({ ...p, type: "urn:other" }), p.code),
    null,
  );
  assert.equal(get.problemFrom({ problem: p }), null);
  assert.equal(
    get.problemFrom(
      Object.assign(new TransportError("offline"), { problem: p }),
    ),
    null,
  );
  return true;
});
await assert.rejects(remove({ taskId: 1 }, { headers }), (error) => {
  assert.equal(remove.problemFrom(error)?.code, "task_locked");
  assert.equal(get.problemFrom(error), null);
  assert.equal(api.history.problemFrom(error)?.code, "task_locked");
  return true;
});
await assert.rejects(
  async () => {
    await using stream = await changes({ taskId: 1 });
    for await (const item of stream) assert.equal(item, 1);
  },
  (error) => {
    assert.equal(changes.problemFrom(error)?.code, "task_locked");
    assert.equal(remove.problemFrom(error), null);
    return true;
  },
);
