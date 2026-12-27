import assert from "node:assert/strict";
import { WebSocketProjectMissingError } from "@example/api/projects";
import {
  ApiError,
  EventStreamParseError,
  EventStreamError,
  WebSocketRequestTimeoutError,
  WebSocketConnectionLostError,
  WebSocketRemoteError,
  createClient,
  HttpError,
  TransportError,
  ProblemError,
  ProtocolError,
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
{
  const started = Promise.withResolvers();
  const resume = Promise.withResolvers();
  const offline = new TypeError("offline");
  const sent = [];
  const mixed = createClient({
    baseUrl,
    auth: {
      async onCredentialsExpired() {
        started.resolve();
        await resume.promise;
        throw offline;
      },
    },
    async fetch(url) {
      sent.push(url.pathname);
      return new Response(null, { status: 401 });
    },
    websocket: { socketFactory: () => assert.fail("unexpected handshake") },
  });
  try {
    const first = mixed.projects.get({ projectId: 1 });
    await started.promise;
    const waiting = [
      first,
      Array.fromAsync(mixed.projects.events({ projectId: 2, xStreamTag: "test" })),
      mixed.projects.cancel({ projectId: 3 }),
    ];
    await new Promise((resolve) => setImmediate(resolve));
    resume.resolve();
    for (const call of waiting)
      await assert.rejects(call, (error) => {
        assert.ok(error instanceof TransportError);
        assert.equal(error.renewal, "failed");
        assert.equal(error.code, "credentials_renewal_failed");
        assert.equal(error.cause, offline);
        return true;
      });
    assert.deepEqual(sent, ["/projects/1"]);
  } finally {
    await mixed.close();
  }
}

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
    (error) => error instanceof HttpError && error.status === 401 &&
      error.renewal === "renewed",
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
    api.projects.cancel({ projectId: 1 }),
    api.projects.cancel({ projectId: 1 }),
  ]);
  assert.ok(seen.includes("websocket"));
  await assert.rejects(
    session.projects.cancel({ projectId: 1 }),
    (error) =>
      error instanceof WebSocketError &&
      error instanceof TransportError &&
      error instanceof ApiError,
  );
  await session.projects.cancel({ projectId: 1 });
  assert.equal(renewals, 1);
  for (const [run, operation, status] of [
    [() => api.projects.get({ projectId: 0 }), api.projects.get, 404],
    [() => events(0), api.projects.events, 404],
    [() => events(2), api.projects.events, undefined],
    [() => api.projects.cancel({ projectId: 0 }), api.projects.cancel, undefined],
  ]) {
    await assert.rejects(run, (error) => {
      const problem = problemFrom(error);
      assert.deepEqual(operation.problemFrom(error), problem);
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
  await assert.rejects(api.projects.cancel({ projectId: 1 }), {
    name: "AbortError",
  });
  await assert.rejects(events(1));
  assert.deepEqual(await other.projects.get({ projectId: 1 }), { id: 1 });
} finally {
  await Promise.all([api.close(), other.close(), writer.close(), session.close()]);
}


const missing = {
  code: "project_missing",
  type: "https://api.example.com/problems/project_missing",
  title: "Project missing",
  replacement: null,
};
for (const [body, media, kind, code] of [
  [missing, "application/problem+json", ProblemError, "project_missing"],
  [{ ...missing, status: 404 }, "application/problem+json", ProblemError, "project_missing"],
  [{ ...missing, type: "urn:unknown" }, "application/problem+json", ProblemError, "project_missing"],
  [{ ...missing, code: "other" }, "application/problem+json", ProtocolError, "protocol_error"],
  [{ ...missing, status: 410 }, "application/problem+json", ProtocolError, "protocol_error"],
  [{ code: 42 }, "application/problem+json", ProtocolError, "protocol_error"],
  [missing, "application/json", HttpError, "http_404"],
]) {
  const parity = createClient({
    baseUrl,
    fetch: async () => Response.json(body, { status: 404, headers: { "content-type": media } }),
  });
  try {
    for (const run of [
      () => parity.projects.get({ projectId: 0 }),
      () => Array.fromAsync(parity.projects.events({ projectId: 0, xStreamTag: "test" })),
    ]) {
      await assert.rejects(run, (error) => {
        assert.ok(error instanceof kind);
        assert.equal(error.status, 404);
        assert.equal(error.code, code);
        if (error instanceof ProblemError) assert.equal(error.problem.status, 404);
        const local = parity.projects.get.problemFrom(error);
        if (kind === ProblemError && body.type === missing.type) {
          assert.equal(local?.status, 404);
        } else {
          assert.equal(local, null);
        }
        return true;
      });
    }
  } finally {
    await parity.close();
  }
}
