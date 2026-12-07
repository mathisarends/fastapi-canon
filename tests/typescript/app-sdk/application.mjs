import assert from "node:assert/strict";
import {
  createClient,
  ProblemError,
  RtcError,
  problemCodes,
  problemFrom,
} from "@example/api";

const baseUrl = process.argv[2];
let token = "expired";
let refreshes = 0;
const seen = [];
const ready = Promise.withResolvers();
const api = createClient({
  baseUrl,
  auth: {
    async getCredentials({ transport, url, signal }) {
      assert.equal(signal.aborted, false);
      assert.equal(url.host, new URL(baseUrl).host);
      const current = token;
      seen.push(transport);
      if (seen.length === 2) ready.resolve();
      if (current === "expired") await ready.promise;
      return {
        headers: { authorization: "Bearer " + current },
        query: { ticket: current },
      };
    },
    async onCredentialsExpired() {
      refreshes++;
      token = "current";
    },
  },
});
const other = createClient({
  baseUrl,
  headers: { authorization: "Bearer current" },
});
async function events(id) {
  return Array.fromAsync(
    api.projects.events({ project_id: id, "X-Stream-Tag": "test" }),
  );
}
try {
  assert.deepEqual(seen, []);
  const expired = await Promise.allSettled([
    api.projects.get({ project_id: 1 }),
    events(1),
  ]);
  assert.deepEqual(
    expired.map((result) => result.reason.status),
    [401, 401],
  );
  assert.equal(refreshes, 1);
  assert.deepEqual(seen.sort(), ["http", "sse"]);
  assert.deepEqual(await api.projects.get({ project_id: 1 }), { id: 1 });
  assert.deepEqual(await events(1), [{ sequence: 1 }]);
  await Promise.all([
    api.projects.cancel({ project_id: 1 }),
    api.projects.cancel({ project_id: 1 }),
  ]);
  assert.ok(seen.includes("rpc"));
  for (const [run, status] of [
    [() => api.projects.get({ project_id: 0 }), 404],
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
  await assert.rejects(api.projects.get({ project_id: 1 }), {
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
  assert.deepEqual(await other.projects.get({ project_id: 1 }), { id: 1 });
} finally {
  await Promise.all([api.close(), other.close()]);
}
