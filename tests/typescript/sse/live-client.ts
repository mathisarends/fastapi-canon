import assert from "node:assert/strict";
import { createClient, ProblemError } from "../../../examples/sse/agent_runs/generated/src/index.js";
import type { RunEvent } from "../../../examples/sse/agent_runs/generated/src/index.js";

const client = createClient({ baseUrl: process.argv[2]!, headers: { Authorization: "Bearer demo-token" } });
const events: RunEvent[] = [];
for await (const event of client.streamRunEvents({ runId: "e2e", delay: 0.001 })) {
  events.push(event);
}
assert.deepEqual(events[0], { type: "run.started", runId: "e2e" });
assert.equal(events.at(-1)?.type, "run.completed");
assert.equal(events.filter(event => event.type === "token.delta").map(event => event.text).join(""), "Hello 世界 👋");
const posted: RunEvent[] = [];
for await (const event of client.streamPrompt({ runId: "post", body: { prompt: "typed streams" } })) posted.push(event);
assert.equal(posted.filter(event => event.type === "token.delta").length, 2);
const anonymous = createClient({ baseUrl: process.argv[2]! });
try {
  for await (const event of anonymous.streamPrompt({ runId: "post", body: { prompt: "denied" } })) {
    assert.fail(`Unexpected event ${event.type}`);
  }
  assert.fail("Expected authentication to fail");
} catch (error) {
  // Canon streams report HTTP failures as problem details.
  assert.ok(error instanceof ProblemError);
  assert.ok(error.problem.status === 401 || error.problem.status === 403);
}
console.log("Pydantic -> FastAPI -> OpenAPI -> generated Fetch client: passed");
