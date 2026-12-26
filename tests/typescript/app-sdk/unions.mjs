import assert from "node:assert/strict";
import test from "node:test";
import { createClient } from "@example/api";

async function roundtrip(body, response) {
  let sent;
  await using api = createClient({
    baseUrl: "https://example.test",
    fetch: async (_url, init) => {
      sent = JSON.parse(init.body);
      return Response.json(response ?? sent);
    },
  });
  return { result: await api.unions.echo({ body }), sent };
}

const item = { item_id: 1, item_state: "open", item_color: "red" };
const newItem = { item_id: 1, item_state: "archived", item_color: "green" };
const sdkItem = { itemId: 1, itemState: "open", itemColor: "red" };
const newSdkItem = { itemId: 1, itemState: "archived", itemColor: "green" };
for (const [name, key, wire, sdk] of [
  [
    "a missing required field outweighs a matching literal",
    "outcomes",
    { status: "failed", job_id: 7 },
    { status: "failed", jobId: 7 },
  ],
  [
    "an undeclared field outweighs a matching literal",
    "outcomes",
    { status: "failed", job_id: 7, error_message: "x" },
    { status: "failed", jobId: 7, errorMessage: "x" },
  ],
  [
    "a nested union contributes its fitting variant",
    "outcomes",
    { status: "expired", expired_at: "now" },
    { status: "expired", expiredAt: "now" },
  ],
  [
    "a new enum value keeps the variant that declares the fields",
    "outcomes",
    { status: "crashed", error_message: "x" },
    { status: "crashed", errorMessage: "x" },
  ],
  ["an optional member stays null", "outcomes", null, null],
  [
    "a matching literal breaks ties between fitting variants",
    "changes",
    { object: "event", type: "deleted", changed_item: item },
    { object: "event", type: "deleted", changedItem: item },
  ],
  [
    "nested new enum values do not outweigh a mismatched literal",
    "changes",
    { object: "event", type: "created", changed_item: newItem },
    { object: "event", type: "created", changedItem: newSdkItem },
  ],
  [
    "a shared constant selects no variant",
    "changes",
    { object: "event", type: "synced", changed_item: item },
    { object: "event", type: "synced", changedItem: sdkItem },
  ],
])
  test(name, async () => {
    const { result, sent } = await roundtrip(
      { [key]: [sdk] },
      { [key]: [wire] },
    );
    assert.deepEqual(result[key], [sdk]);
    assert.deepEqual(sent[key], [wire]);
  });

test("recursive variants inspect each node a bounded number of times", async () => {
  const kinds = ["add", "sub", "mul", "div", "min", "max", "pow", "mod"];
  let nodes = 0;
  let reads = 0;
  function build(depth) {
    const nodeKind = kinds[nodes++ % kinds.length];
    const children = depth ? [build(depth - 1), build(depth - 1)] : [];
    return {
      nodeKind,
      get childNodes() {
        if (++reads > 127 * 2 * (kinds.length + 1))
          throw new Error("Repeated traversal of the same subtree");
        return children;
      },
    };
  }
  const { result, sent } = await roundtrip({ expression: build(6) });
  assert.equal(nodes, 127);
  let decoded = result.expression;
  let encoded = sent.expression;
  for (let depth = 0; depth < 6; depth++) {
    decoded = decoded.childNodes[1];
    encoded = encoded.child_nodes[1];
  }
  assert.deepEqual(Object.keys(decoded), ["nodeKind", "childNodes"]);
  assert.deepEqual(Object.keys(encoded), ["node_kind", "child_nodes"]);
});
