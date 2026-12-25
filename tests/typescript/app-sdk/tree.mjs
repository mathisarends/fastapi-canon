import assert from "node:assert/strict";
import { createClient } from "@example/api";

const value = {
  nodeId: 1,
  childNodes: [
    {
      nodeId: 2,
      collection: [{ firstId: "1" }],
      nested: { innerValue: null },
      branchData: { eventKind: "free", eventData: { node_id: "unchanged" } },
    },
  ],
  branchData: { eventKind: "typed", eventData: { nodeId: 3 } },
  nested: { innerValue: { secondId: "2" } },
  collection: [{ secondId: "3" }],
  byKey: { customer_number: { secondId: "4" } },
  pair: ["member", { secondId: "5" }],
  nodePair: [{ nodeId: 4 }, { node_id: 5 }],
  extraValue: { assetKey: "a", displayId: "b" },
};
const wire = {
  node_id: 1,
  child_nodes: [
    {
      node_id: 2,
      collection: [{ first_id: "1" }],
      nested: { inner_value: null },
      branch_data: { event_kind: "free", event_data: { node_id: "unchanged" } },
    },
  ],
  branch_data: { event_kind: "typed", event_data: { node_id: 3 } },
  nested: { inner_value: { second_id: "2" } },
  collection: [{ second_id: "3" }],
  by_key: { customer_number: { second_id: "4" } },
  pair: ["member", { second_id: "5" }],
  node_pair: [{ node_id: 4 }, { node_id: 5 }],
  extra_value: { asset_key: "a", "display-id": "b" },
};
const bodies = [];
await using api = createClient({
  baseUrl: "https://example.test",
  fetch: async (url, init) => {
    bodies.push(init.body);
    return Response.json(wire);
  },
});
const post = (contentType, value) =>
  api.wire.tree({ body: { contentType, value } });
assert.deepEqual(await post("application/json", value), value);
assert.deepEqual(JSON.parse(bodies[0]), wire);
assert.deepEqual(
  await post("application/x-www-form-urlencoded", { itemCount: 8 }),
  value,
);
assert.equal(bodies[1].toString(), "item_count=8");
await post("multipart/form-data", {
  itemCount: 3,
  uploadFile: new Blob(["hello"]),
});
assert.equal(bodies[2].get("item_count"), "3");
assert.equal(await bodies[2].get("upload_file").text(), "hello");
await assert.rejects(
  post("application/json", { nodeId: 1, node_id: 2 }),
  /Duplicate field/,
);
