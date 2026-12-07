import assert from "node:assert/strict";
import {
  createClient,
  ProblemError,
  RtcError,
  problemCodes,
  problemFrom,
} from "@example/api";

const baseUrl = process.argv[2];
const api = createClient({ baseUrl });
const other = createClient({ baseUrl });
async function events(id) {
  return Array.fromAsync(api.projects.events({ projectId: id }));
}
try {
  assert.deepEqual(await api.projects.get({ projectId: 1 }), { id: 1 });
  assert.deepEqual(await events(1), [{ sequence: 1 }]);
  await Promise.all([
    api.projects.cancel({ project_id: 1 }),
    api.projects.cancel({ project_id: 1 }),
  ]);
  for (const [run, status] of [
    [() => api.projects.get({ projectId: 0 }), 404],
    [() => events(0), 404],
    [() => events(2), undefined],
    [() => api.projects.cancel({ project_id: 0 }), undefined],
  ]) {
    await assert.rejects(run, (error) => {
      const problem = problemFrom(error);
      assert.equal(problem?.code, problemCodes.projectMissing);
      assert.equal(problem.detail, "Choose another project.");
      assert.equal(problem.replacement, null);
      assert.equal(problem.status, status);
      if (status === undefined) assert.ok(error instanceof ProblemError);
      return true;
    });
  }
  await api.close();
  await api.close();
  await assert.rejects(api.projects.get({ projectId: 1 }), {
    name: "AbortError",
  });
  await assert.rejects(api.projects.cancel({ project_id: 1 }), {
    name: "AbortError",
  });
  await assert.rejects(events(1));
  await assert.rejects(
    api.studio.clock.connect(),
    (error) => error instanceof RtcError && error.code === "aborted",
  );
  assert.deepEqual(await other.projects.get({ projectId: 1 }), { id: 1 });
} finally {
  await Promise.all([api.close(), other.close()]);
}
