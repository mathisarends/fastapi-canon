# 26. TypeScript client

[Generate the package](06-codegen.md#one-typescript-package) and import `createClient`.

## Authentication

With cookies in a browser:

```ts
const api = createClient({
  baseUrl: "/",
  credentials: "include",
  auth: {
    async onCredentialsExpired({ client, signal, url }) {
      if (url.pathname.endsWith("/auth/login")) return false;
      await client.auth.refresh({ signal });
    },
  },
});
```

With tokens. Browser WebSockets cannot send headers, so use a query ticket:

```ts
const api = createClient({
  baseUrl,
  auth: {
    async getCredentials({ transport, url, signal }) {
      if (transport === "http" || transport === "sse") {
        return { headers: { Authorization: `Bearer ${await tokens.read(signal)}` } };
      }
      return { query: { ticket: await tokens.socketTicket(url, signal) } };
    },
    onCredentialsExpired: ({ signal }) => tokens.refresh(signal),
  },
});
```

| When credentials expire | What happens |
| --- | --- |
| GET, HEAD and SSE reads in flight | Share one renewal and retry once |
| Other methods in flight | The original 401, unless `auth.allowWriteRetry(...)` returns `true` |
| Calls started during renewal | Wait for it. A technical failure stops them before sending. |
| Renewal exceeds `auth.renewalTimeoutMs` | `TransportError` with code `credentials_renewal_timeout`. Default 30 seconds. `null` disables the limit. |
| WebSocket closed with `credentials_expired`, or handshake refused | Connects again after renewal, a handshake once. `false` keeps the failure. |

Use `client` inside the callback. Calling `api` can deadlock with `renewalTimeoutMs: null`.

Check [renewal outcomes](15-authentication.md#credential-renewal).
A browser handshake with `confirmed: false` can mean an outage.

```ts
import { ApiError } from "@example/projects";

try {
  await api.projects.get({ projectId: 1 });
} catch (error) {
  if (!(error instanceof ApiError)) throw error;
  if (error.renewal === "rejected") promptForLogin();
  else if (error.renewal === "failed") showUnavailable(error.cause);
  else throw error;
}
```

## Reconnect

```ts
import { createClient, type WebSocketOptions } from "@example/projects";

const websocket: WebSocketOptions = { reconnect: true, reconnectMaxAttempts: 20 };
const api = createClient({ baseUrl, auth, websocket });
for await (const event of await api.home.watch({ signal })) apply(event);
```

- With `auth`, the client stops after three attempts by default.
- Set a limit for browsers. They also retry a server that always refuses.
- Sent calls are never repeated.

## Timeouts

```ts
const api = createClient({ baseUrl, timeoutMs: 15_000 });
await api.projects.get({ projectId: 42 }, { timeoutMs: 3_000 });
```

| Transport | `timeoutMs` covers |
| --- | --- |
| HTTP | The whole call with renewal, retries and body. `null` disables it. |
| Download `.stream()` | Opening it. |
| SSE | Opening the stream. Override with `openTimeoutMs`. Limit quiet streams with `idleTimeoutMs`. |
| WebSocket | Nothing. Set [`requestTimeoutMs`](websockets/08-clients.md#connection-options). |
| WebRTC | Nothing. Pass [`timeoutMs`](11-webrtc.md) to the viewer. |

Unlimited by default.

## HTTP

| Response | Result |
| --- | --- |
| JSON | Declared TypeScript type, without runtime validation |
| Text or download | `string` or `Blob`. [Stream](08-file-transfers.md#read-a-download-while-it-arrives) large files. |
| Empty success or `-> None` | `undefined` |
| `-> Task \| None` | `Task` or `null` |
| Declared redirect | Fetch `Response`. Browsers hide the location and report status `0`. |
| Canon problem | [`ProblemError`](#problems) |
| Other HTTP errors | `HttpError` |
| Undeclared media type or invalid JSON | `ProtocolError` |
| Connection failure | `TransportError` with original `cause` |
| Timeout | `HttpTimeoutError`, a `TransportError` with code `request_timeout` |

Pass `headers`, `signal`, `timeoutMs`, `keepalive` or `cache` for one request:

```ts
await api.sessions.end({ sessionId: id }, { keepalive: true });
```

For multiple media types, pass `body: { contentType, value }`. Upload a `File` or `Blob`.

A custom `fetch` can throw its own `ApiError`:

```ts
import { ApiError, createClient } from "@example/projects";

class OfflineError extends ApiError {}

const api = createClient({
  baseUrl,
  fetch: async (input, init) => {
    if (!navigator.onLine) throw new OfflineError("You are offline");
    return fetch(input, init);
  },
});
```

HTTP calls and SSE streams pass it on unchanged.

## Typed IDs

Use the [same ID](22-contracts.md#typed-ids) for HTTP results and WebSocket calls.

```ts
import { TaskId } from "@example/projects/tasks";

const [recent] = await api.tasks.recent();
const taskId = recent?.id ?? TaskId.parse(params.taskId);
const selected: TaskId = await api.tasks.select({ taskId });
// Raw numbers and other ID types fail type checking.
```

Use unique ASCII names starting with an uppercase letter. Avoid SDK exports and
`Record`. Invalid inputs throw `TypeError`.

| Python base | `.parse(value)` accepts |
| --- | --- |
| `int` | Safe integers or decimal strings without padding |
| `str` | Nonblank strings, preserved verbatim |
| `UUID` | Hyphenated UUID strings |

## Field names

```ts
const project = await api.projects.get({ projectId: 42 }); // project_id on the wire
project.ownerId;
project.labels["external_id"]; // dictionary keys stay unchanged
```

| Wire field | TypeScript field |
| --- | --- |
| `avatarURL` | `avatarUrl` |
| `2fa_enabled` | `_2faEnabled` |
| `to_string` | `_toString` |
| `constructor` | `_constructor` |
| `then` | `_then` |
| `__proto__` | `proto` |

## Problems

Operations with declared problems or inputs expose `.problemFrom`. Rethrow unmatched errors.

```ts
import { ProblemCode } from "@example/projects";
import type { GetProblem } from "@example/projects/tasks";

try {
  return await api.tasks.get({ taskId });
} catch (error) {
  const problem: GetProblem | null = api.tasks.get.problemFrom(error);
  if (!problem) throw error;
  switch (problem.code) {
    case ProblemCode.TASK_MISSING:
      return showMissing(problem.taskId);
    case ProblemCode.LOGIN_REQUIRED:
    case ProblemCode.VALIDATION_ERROR:
      throw error;
    default:
      return problem satisfies never;
  }
}
```

The local helper returns `null` for transport failures, undeclared problems and
internal errors. Wrap the whole loop for streams.

```ts
import { ProblemCode, problemFrom } from "@example/homes";

const problem = problemFrom(error);
switch (problem?.code) {
  case ProblemCode.HOME_REJECTED:
    return show(problem.reason);
  case ProblemCode.DEVICE_NOT_FOUND:
    return show(problem.deviceId);
}
```

`problemFrom(error)` works across HTTP, SSE and WebSockets. Pass a code to narrow:
`problemFrom(error, ProblemCode.LOGIN_REQUIRED)`. See the [error classes](06-codegen.md#errors-in-clients).

## Show validation errors in a form

```ts
import { IssueCode, ProblemCode, type InputIssue } from "@example/projects";
import type { CreateField } from "@example/projects/projects";

const hints: Partial<Record<IssueCode, string>> = { [IssueCode.TOO_SHORT]: "Too short" };
const problem = api.projects.create.problemFrom(error);
switch (problem?.code) {
  case ProblemCode.PROJECT_NAME_TAKEN:
    return showFieldError("name", "This name is taken");
  case ProblemCode.VALIDATION_ERROR:
    for (const issue of problem.issues) {
      const text = hints[issue.code] ?? issue.message;
      if (issue.source === "body" && issue.field !== null) {
        showFieldError(issue.field, text); // "members.0.firstName"
      } else {
        showFormError(text);
      }
    }
    return;
  default:
    throw error;
}
```

| Member | Value |
| --- | --- |
| `source` | `body`, `query`, `path`, `header`, `cookie`, `params` (WebSocket) or `null` |
| `field` | `null` for model validators, unknown fields and ambiguous unions |
| `path` | `["members", 0, "firstName"]`. Keeps wire names when `field` is `null`. |

`error.issues` and the exported `problemFrom(error)` keep the
[wire paths](02-errors.md#built-in-errors).
