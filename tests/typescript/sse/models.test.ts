import assert from "node:assert/strict";
import { test } from "node:test";
import { createClient, TransportError } from "../../fixtures/sse/generated/src/index.js";
import { MetadataMode } from "../../fixtures/sse/generated/src/index.js";
import type { FixtureEvent, NestedEvent } from "../../fixtures/sse/generated/src/index.js";

const nested: NestedEvent = {
  type: "nested",
  externalId: "1",
  metadata: { labels: ["typed"], limits: { max: 2 }, note: null, mode: MetadataMode.FAST },
  children: [],
};

export function narrow(event: FixtureEvent): string | number {
  switch (event.type) {
    case "nested": return event.externalId;
    case "done": return event.count;
    default: {
      const never: never = event;
      return never;
    }
  }
}

test("nested models, recursive arrays, nullable fields, aliases and typed parameters", async () => {
  const fetch: typeof globalThis.fetch = async (url, init) => {
    assert.equal(String(url), "http://example.test/nested/1?labels=a&labels=b");
    assert.equal(new Headers(init?.headers).get("x-trace"), "trace");
    const { externalId, ...rest } = nested;
    const payload = { ...rest, "external-id": externalId };
    return new Response(`data: ${JSON.stringify(payload)}\n\n`, { headers: { "Content-Type": "text/event-stream" } });
  };
  const client = createClient({ baseUrl: "http://example.test", fetch });
  for await (const event of client.nestedEvents({ itemId: 1, labels: ["a", "b"], xTrace: "trace" })) {
    assert.deepEqual(event, nested);
    assert.equal(narrow(event), "1");
  }
});


test("envelope metadata is per frame and a missing completion is a transport error", async () => {
  const wire = [
    "id: stale\n\n",
    "event: unknown\nid: 3\ndata: {\"type\":\"future\"}\n\n",
    "event: token.delta\r\nid: a\x00b\r\ndata: {\"type\":\"token.delta\",\"token-text\":\"one\"}\r\n\r\n",
  ].join("");
  const fetch: typeof globalThis.fetch = async () => new Response(wire, {
    headers: { "Content-Type": "text/event-stream" },
  });
  const client = createClient({baseUrl: "http://example.test",fetch});
  const events = client.runs.events({}, {unknownEvents:"ignore"})[Symbol.asyncIterator]();
  assert.deepEqual((await events.next()).value, {
    event: "token.delta", id: undefined, data: {type:"token.delta", tokenText:"one"},
  });
  await assert.rejects(events.next(), TransportError);
});
