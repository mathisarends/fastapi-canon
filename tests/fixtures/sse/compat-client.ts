import { createClient } from "./generated/src/index.ts";
import assert from "node:assert/strict";

const baseUrl = process.argv[2]!;
const client = createClient({ baseUrl });

async function state(id: string): Promise<string[]> {
  return (await fetch(`${baseUrl}/lifecycle/${id}`, { signal: AbortSignal.timeout(3000) })).json();
}

for (const mode of ["break", "abort"] as const) {
  const id = `typescript_${mode}`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 3000);
  try {
    const events = client.openStream({ streamId: id }, { signal: controller.signal });
    if (mode === "break") {
      for await (const event of events) {
        if (event.n !== 1) throw new Error("Wrong first event");
        if ((await state(id)).length !== 1) throw new Error("Stream ended before consumption");
        break;
      }
    } else {
      const iterator = events[Symbol.asyncIterator]();
      if ((await iterator.next()).value?.n !== 1) throw new Error("Wrong first event");
      controller.abort();
      try {
        await iterator.next();
        throw new Error("Expected cancellation");
      } catch (error) {
        if (!(error instanceof Error) || error.name !== "AbortError") throw error;
      }
    }
    const deadline = Date.now() + 3000;
    while (true) {
      const closed = await state(id);
      if (closed.includes("generator_closed") && closed.includes("dependency_closed")) break;
      if (Date.now() > deadline) throw new Error("Server did not close stream and dependency");
      await new Promise(resolve => setTimeout(resolve, 10));
    }
  } finally {
    clearTimeout(timer);
    controller.abort();
  }
}

for await (const event of client.nestedEvents({ itemId: 42, labels: ["a b", "c&d"], xTrace: "trace" })) {
  if (event.type === "nested" && (event.metadata.labels.join("|") !== "a b|c&d" || event.metadata.note !== "trace")) {
    throw new Error("Wire values changed");
  }
}
for await (const event of client.created()) {
  if (event.n !== 2) throw new Error("Custom success status failed");
}

for (const input of [{}, { limit: null, xLimit: null }, { limit: 2, xLimit: 3 }]) {
  for await (const event of client.nullableParameters(input)) {
    if (event.n !== ((input.limit ?? 0) + (input.xLimit ?? 0))) throw new Error("Nullable parameter serialization failed");
  }
}
assert.throws(() => client.requiredNullableParameters({ limit: null, xLimit: 1 }), /Required query parameter limit/);
assert.throws(() => client.requiredNullableParameters({ limit: 1, xLimit: null }), /Required header parameter x-limit/);
for await (const event of client.requiredNullableParameters({ limit: 2, xLimit: 3 })) {
  assert.equal(event.n, 5);
}

const attempts: (string | null)[] = [];
const replay = createClient({
  baseUrl,
  fetch: async (url, init) => {
    attempts.push(new Headers(init?.headers).get("Last-Event-ID"));
    const response = await fetch(url, init);
    if (attempts.length > 1) return response;
    const text = (await response.text()).replaceAll("\r\n", "\n");
    return new Response(text.split('data: {"n":5}')[0], { headers: response.headers });
  },
});
const log: number[] = [];
for await (const item of replay.recorded.log({ resume: true })) log.push(item.n);
assert.deepEqual(log, [1, 2, 3, 4, 5]);
assert.deepEqual(attempts, [null, "four"]);
