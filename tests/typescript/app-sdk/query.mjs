import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer } from "node:http";
import { MutationObserver, QueryClient } from "@tanstack/query-core";
import { createClient } from "@example/api";
import { createQueryOptions } from "@example/api/query";

const sent = [];
await using api = createClient({
  baseUrl: process.argv[2],
  auth: { getCredentials: () => ({ headers: { authorization: "test" } }) },
  fetch: (input, init) => {
    sent.push(new Headers(init.headers));
    return fetch(input, init);
  },
});
const { queries, mutations, keys } = createQueryOptions(api);
const client = new QueryClient();

const archived = queries.projects.listProjects(
  { archived: true },
  { headers: { tenant: "acme" }, timeoutMs: 5_000 },
);
assert.deepEqual(archived.queryKey, [
  "projects",
  "listProjects",
  { archived: true },
]);
assert.deepEqual(await client.fetchQuery(archived), [
  { id: 1, name: "acme", archived: true },
]);
assert.equal(sent.at(-1).get("authorization"), "test");
assert.deepEqual(client.getQueryData(archived.queryKey), [
  { id: 1, name: "acme", archived: true },
]);

const first = queries.projects.listProjects({ archived: true, limit: 1 });
const one = queries.projects.get({ projectId: 7 });
const members = queries.projects.members.listMembers({ projectId: 7 });
const status = queries.status();
assert.deepEqual(queries.projects.listProjects().queryKey, [
  "projects",
  "listProjects",
  {},
]);
assert.deepEqual(status.queryKey, ["status"]);
assert.deepEqual(await client.query({ ...one, staleTime: 60_000 }), {
  id: 7,
  name: "one",
  archived: false,
});
assert.deepEqual(await client.fetchQuery(members), [
  { userId: "7", role: "owner" },
]);
assert.deepEqual(await client.fetchQuery(status), { ready: true });
assert.equal(await client.fetchQuery(queries.projects.current()), null);
await client.fetchQuery(first);

/** Marks the matching entries stale and returns which of the five are. */
async function invalidated(filters) {
  await client.resetQueries();
  for (const options of [archived, first, one, members, status]) {
    await client.fetchQuery(options);
  }
  await client.invalidateQueries({ ...filters, refetchType: "none" });
  return [archived, first, one, members, status].map(
    (options) => client.getQueryState(options.queryKey).isInvalidated,
  );
}

assert.deepEqual(await invalidated({ queryKey: keys.projects.all }), [
  true,
  true,
  true,
  true,
  false,
]);
assert.deepEqual(
  await invalidated({ queryKey: keys.projects.listProjects() }),
  [true, true, false, false, false],
);
assert.deepEqual(
  await invalidated({ queryKey: keys.projects.listProjects({ limit: 1 }) }),
  [false, true, false, false, false],
);
assert.deepEqual(
  await invalidated({
    queryKey: keys.projects.listProjects({ archived: true }),
    exact: true,
  }),
  [true, false, false, false, false],
);
assert.deepEqual(await invalidated({ queryKey: keys.projects.members.all }), [
  false,
  false,
  false,
  true,
  false,
]);
assert.deepEqual(await invalidated({ queryKey: keys.status() }), [
  false,
  false,
  false,
  false,
  true,
]);

const missing = queries.projects.get({ projectId: 404 });
await assert.rejects(client.fetchQuery(missing), (error) => {
  assert.equal(api.projects.get.problemFrom(error)?.code, "project_missing");
  return true;
});

const rename = new MutationObserver(client, {
  ...mutations.projects.rename({ headers: { "x-trace": "rename" } }),
  onSuccess: () => client.invalidateQueries({ queryKey: keys.projects.all }),
});
assert.deepEqual(
  await rename.mutate({ projectId: 7, body: { name: "renamed" } }),
  { id: 7, name: "renamed", archived: false },
);
assert.equal(sent.at(-1).get("x-trace"), "rename");
const invite = new MutationObserver(
  client,
  mutations.projects.members.invite(),
);
assert.deepEqual(
  await invite.mutate({ projectId: 7, body: { userId: "ada" } }),
  { userId: "ada", role: "7" },
);
const archive = new MutationObserver(client, mutations.projects.archive());
assert.deepEqual(await archive.mutate(), [
  { id: 0, name: "old", archived: true },
]);
const remove = new MutationObserver(client, mutations.projects.remove());
assert.equal(await remove.mutate({ projectId: 7 }), undefined);
assert.equal(
  await new MutationObserver(client, mutations.reset()).mutate(),
  undefined,
);

for (const name of ["changes", "export", "ping", "search"]) {
  assert.equal(name in queries.projects, false);
  assert.equal(name in keys.projects, false);
}
assert.equal("changes" in mutations.projects, false);

const closed = Promise.withResolvers();
const silent = createServer((request) => request.on("close", closed.resolve));
silent.listen(0, "127.0.0.1");
await once(silent, "listening");
await using waiting = createClient({
  baseUrl: "http://127.0.0.1:" + silent.address().port,
});
const pending = createQueryOptions(waiting).queries.status();
const settled = client.fetchQuery(pending).catch(() => undefined);
await once(silent, "request");
await client.cancelQueries({ queryKey: pending.queryKey });
await closed.promise;
await settled;
silent.close();
