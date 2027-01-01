import assert from "node:assert/strict";
import { createClient, problemFrom } from "@example/api";

const baseUrl = process.argv[2];
const member = {
  memberId: 5,
  screenName: "Jane",
  avatarUrl: "/jane.png",
  _2faEnabled: false,
  _toString: "Jane #5",
};
const input = {
  projectId: 42,
  größe: 24,
  maßEinheit: "cm",
  längeInCm: 12,
  memberList: [member],
  byName: { external_key: member, ["__proto__"]: member },
  extraLabels: { member_id: "keep me", ["__proto__"]: "safe" },
  activeMember: null,
};
const expected = structuredClone(input);
const bodies = [];
await using api = createClient({
  baseUrl,
  fetch(url, init) {
    if (init?.body) bodies.push(JSON.parse(init.body));
    return fetch(url, init);
  },
});
assert.deepEqual(await api.projects.save({ body: input }), expected);
assert.deepEqual(await Array.fromAsync(api.projects.events({ body: input })), [
  expected,
]);
for (const body of bodies) {
  assert.equal(body.project_id, 42);
  assert.equal(body.größe, 24);
  assert.equal(body.maß_einheit, "cm");
  assert.equal(body["la\u0308nge_in_cm"], 12);
  assert.deepEqual(body.by_name.external_key, {
    member_id: 5,
    "screen-name": "Jane",
    avatarURL: "/jane.png",
    "2fa_enabled": false,
    to_string: "Jane #5",
  });
  assert.equal(body.extra_labels.member_id, "keep me");
}
assert.equal(bodies.length, 2);
assert.deepEqual(await api.projects.memberTools.mirrorInfo(input), expected);
await using changes = await api.projects.changes(input);
assert.deepEqual((await changes.next()).value, expected);
assert.equal(
  api.projects.echoUrl({ roomId: "a ?#" }),
  baseUrl.replace("http:", "ws:") + "/projects/a%20%3F%23/echo",
);
await using socket = await api.projects.echo({ roomId: "x" });
await socket.send(input);
assert.deepEqual(await socket.receive(), expected);
assert.deepEqual(input, expected);

const gone = { ...input, projectId: 0 };
for (const call of [
  () => api.projects.save({ body: gone }),
  () => Array.fromAsync(api.projects.events({ body: gone })),
  () => api.projects.memberTools.mirrorInfo(gone),
]) {
  await assert.rejects(call, (error) => {
    const problem = problemFrom(error, "project_gone");
    assert.equal(problem?.replacementId, 42);
    assert.equal(problem.replacement_id, undefined);
    assert.equal(error.problem.replacementId, 42);
    return true;
  });
}
