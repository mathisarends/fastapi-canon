import assert from "node:assert/strict";
import { createClient, ProblemError } from "../../../examples/sse/agent_runs/generated/src/index.js";
import type { RunEvent } from "../../../examples/sse/agent_runs/generated/src/index.js";

import { createClient as createFixture, ProblemError as FixtureProblem } from "../../fixtures/sse/generated/src/index.js";
import type { Event, runs } from "../../fixtures/sse/generated/src/index.js";

const fixtures = createFixture({baseUrl: process.argv[2]!});
const frames: Event<runs.RunUpdate>[] = [];
for await (const event of fixtures.runs.events()) {
  frames.push(event);
  if (event.data.type === "token.delta") {
    assert.equal(event.data.tokenText, "one");
  } else {
    assert.equal(event.data.reason, "no quota");
  }
}
assert.deepEqual(frames.map(frame => [frame.event, frame.id]), [
  ["token.delta", "shard:7 /opaque=="], ["token.delta", ""], ["run.failed", undefined],
]);
for await (const done of fixtures.runs.end()) {
  assert.equal(done.data.count, 2);
  assert.equal(done.id, undefined);
  assert.equal(done.event, undefined);
}
const broken = fixtures.runs.events({fail:true})[Symbol.asyncIterator]();
assert.equal((await broken.next()).value.event, "token.delta");
await assert.rejects(broken.next(), FixtureProblem);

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
