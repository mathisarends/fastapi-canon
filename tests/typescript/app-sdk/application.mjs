import assert from "node:assert/strict";
import {
  ApiError,
  EventStreamParseError,
  EventStreamError,
  WebSocketRequestTimeoutError,
  WebSocketConnectionLostError,
  WebSocketRemoteError,
  WebSocketProjectMissingError,
  createClient,
  HttpError,
  TransportError,
  ProblemError,
  problemCodes,
  problemFrom,
  WebSocketError,
} from "@example/api";

assert.ok(EventStreamParseError.prototype instanceof EventStreamError);
assert.ok(WebSocketRequestTimeoutError.prototype instanceof WebSocketError);
const lost = new WebSocketConnectionLostError(true, 1011, "internal_error");
assert.equal(lost.code, "internal_error");
assert.equal(lost.closeCode, 1011);
const remote = new WebSocketRemoteError(-32602, "validation_error", "Invalid", {
  issues: [{ path: ["params", "id"], code: "missing", message: "Required" }],
});
assert.equal(remote.numericCode, -32602);
assert.deepEqual(remote.issues[0].path, ["params", "id"]);

const baseUrl = process.argv[2];
assert.throws(() => createClient({ baseUrl: "/" }), /browser/);
globalThis.location = new URL("/ui/dashboard", baseUrl);
assert.throws(() => createClient({ baseUrl: "//example.org" }), /same-origin/);
let token = "expired";
let refreshes = 0;
const seen = [];
const ready = Promise.withResolvers();
const api = createClient({
  baseUrl: "/",
  auth: {
    async getCredentials({ transport, url, signal }) {
      assert.equal(signal.aborted, false);
      assert.equal(url.host, new URL(baseUrl).host);
      if (transport === "http" && url.pathname === "/projects/1") {
        assert.equal(url.search, "?include_members=true");
      }
      const current = token;
      seen.push(transport);
      if (seen.length === 2) ready.resolve();
      if (current === "expired") await ready.promise;
      return transport === "http" || transport === "sse"
        ? { headers: { authorization: "Bearer " + current } }
        : { query: { ticket: current } };
    },
    async onCredentialsExpired() {
      refreshes++;
      token = "current";
    },
  },
});
const other = createClient({
  baseUrl,
  headers: { authorization: "Bearer current" },
});
let ticket = "expired";
let renewals = 0;
const session = createClient({
  baseUrl: "/",
  auth: {
    getCredentials: () => ({ query: { ticket } }),
    onCredentialsExpired: ({ transport }) => {
      assert.equal(transport, "websocket");
      renewals++;
      ticket = "current";
    },
  },
});
let streamToken = "expired";
const writer = createClient({
  baseUrl,
  auth: {
    getCredentials: () => ({
      headers: { authorization: "Bearer " + streamToken },
    }),
    onCredentialsExpired: () => {
      streamToken = "current";
    },
  },
});
async function events(id) {
  return Array.fromAsync(
    api.projects.events({ projectId: id, xStreamTag: "test" }),
  );
}
try {
  await assert.rejects(
    Array.fromAsync(
      writer.projects.start({ projectId: 1, xStreamTag: "test" }),
    ),
    (error) => error instanceof HttpError && error.status === 401,
  );
  assert.equal(streamToken, "current");
  assert.deepEqual(seen, []);
  // Both requests start with the expired token and repeat after one shared refresh.
  const renewed = await Promise.all([
    api.projects.get({ projectId: 1, includeMembers: true }),
    events(1),
  ]);
  assert.deepEqual(renewed, [{ id: 1 }, [{ sequence: 1 }]]);
  assert.equal(refreshes, 1);
  assert.deepEqual(seen.sort(), ["http", "http", "sse", "sse"]);
  await Promise.all([
    api.projects.cancel({ project_id: 1 }),
    api.projects.cancel({ project_id: 1 }),
  ]);
  assert.ok(seen.includes("websocket"));
  await assert.rejects(
    session.projects.cancel({ project_id: 1 }),
    (error) =>
      error instanceof WebSocketError &&
      error instanceof TransportError &&
      error instanceof ApiError,
  );
  await session.projects.cancel({ project_id: 1 });
  assert.equal(renewals, 1);
  for (const [run, status] of [
    [() => api.projects.get({ projectId: 0 }), 404],
    [() => events(0), 404],
    [() => events(2), undefined],
    [() => api.projects.cancel({ project_id: 0 }), undefined],
  ]) {
    await assert.rejects(run, (error) => {
      const problem = problemFrom(error);
      assert.ok(error instanceof ApiError);
      assert.equal(error.code, problemCodes.projectMissing);
      assert.equal(error.status, status);
      if (error.numericCode !== undefined) assert.ok(error instanceof WebSocketProjectMissingError);
      assert.equal(problem?.code, problemCodes.projectMissing);
      assert.equal(problem.detail, "Choose another project.");
      assert.equal(problem.replacement, null);
      assert.equal(problem.status, status);
      if (status === undefined) assert.ok(error instanceof ProblemError);
      assert.deepEqual(problemFrom(error, "project_missing"), problem);
      assert.equal(problemFrom(error, "validation_error"), null);
      return true;
    });
  }
  await api.close();
  await api.close();
  await assert.rejects(api.projects.get({ projectId: 1 }), {
    name: "AbortError",
  });
  await assert.rejects(api.projects.cancel({ project_id: 1 }), {
    name: "AbortError",
  });
  await assert.rejects(events(1));
  assert.deepEqual(await other.projects.get({ projectId: 1 }), { id: 1 });
} finally {
  await Promise.all([api.close(), other.close(), writer.close(), session.close()]);
}
