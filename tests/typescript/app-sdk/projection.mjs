import assert from "node:assert/strict";
import test from "node:test";
import { createClient } from "@example/api";

async function roundtrip(input, response) {
  let sent;
  await using api = createClient({
    baseUrl: "https://example.test",
    fetch: async (_url, init) => {
      sent = JSON.parse(init.body);
      return Response.json(response ?? sent);
    },
  });
  const result = await api.wire.tree({
    body: input,
  });
  return { sent, result };
}

test("unrecognized enum values do not change nullable model keys", async () => {
  const author = { displayName: "Ada", role: "new" };
  const expected = { display_name: "Ada", role: "new" };
  const { sent, result } = await roundtrip({ author }, { author: expected });
  assert.deepEqual(result.author, author);
  assert.deepEqual(sent.author, expected);
});

test("a union tag takes precedence over unrelated matching literals", async () => {
  const bank = { paymentKind: "bank", country: "DE", currency: "EUR", bankId: "42" };
  const wire = { payment_kind: "bank", country: "DE", currency: "EUR", bank_id: "42" };
  const input = { payment: bank, receipt: bank };
  const expected = { payment: wire, receipt: wire };
  const { sent, result } = await roundtrip(input, expected);
  assert.deepEqual(sent, expected);
  assert.deepEqual(result, input);
});

for (const tagged of [true, false]) {
  test(`bounded subtree visits with tagged=${tagged}`, async () => {
    let reads = 0;
    let item = { leafId: 7 };
    for (let i = 0; i < 13; i++) {
      const next = item;
      item = {
        get nextStep() {
          if (++reads > 400)
            throw new Error("Repeated traversal of the same subtree");
          return next;
        },
        ...(tagged ? { variant: "right" } : {}),
      };
    }
    const key = tagged ? "tagged" : "untyped";
    const { sent, result } = await roundtrip({ [key]: item });
    let next = sent[key];
    for (let i = 0; i < 13; i++) next = next.next_step;
    assert.equal(next.leaf_id, 7);
    let decoded = result[key];
    for (let i = 0; i < 13; i++) decoded = decoded.nextStep;
    assert.equal(decoded.leafId, 7);
    assert.ok(reads <= (tagged ? 13 : 100), "unexpected reads: " + reads);
  });
}
