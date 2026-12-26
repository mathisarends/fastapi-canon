import assert from "node:assert/strict";
import { createClient, ProblemError, ProtocolError } from "@example/api";

const baseUrl = process.argv[2];
const rejects = async (options, status, expected) => {
  const api = createClient({ baseUrl, ...options });
  try {
    for (const run of [
      () => api.reports.get({ status }),
      () => Array.fromAsync(api.reports.events({ status })),
    ])
      await assert.rejects(run, expected);
  } finally {
    await api.close();
  }
};

for (const [status, code] of [
  [401, "http_401"],
  [403, "http_403"],
  [404, "report_missing"],
  [409, "http_409"],
  [413, "http_413"],
])
  await rejects({}, status, (error) => {
    assert.ok(error instanceof ProblemError, error);
    assert.deepEqual([error.status, error.code], [status, code]);
    assert.equal(error.problem.retryAfter, status === 404 ? 3 : undefined);
    return true;
  });

const problem = { type: "about:blank", title: "Forbidden", code: "http_401" };
const fetch = async () =>
  Response.json(problem, {
    status: 403,
    headers: { "content-type": "application/problem+json" },
  });
await rejects({ fetch }, 403, ProtocolError);
