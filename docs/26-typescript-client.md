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
| SSE | Opening the stream. Override with `openTimeoutMs`. Limit quiet streams with `idleTimeoutMs`. |
| WebSocket | Nothing. Set [`requestTimeoutMs`](websockets/08-clients.md#connection-options). |
| WebRTC | Nothing. Pass [`timeoutMs`](11-webrtc.md) to the viewer. |

Unlimited by default.

## HTTP

| Response | Result |
| --- | --- |
| JSON | Declared TypeScript type, without runtime validation |
| Text or download | `string` or `Blob` |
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

```python
from typing import NewType
from pydantic import BaseModel

TaskId = NewType("TaskId", int)
UserId = NewType("UserId", int)


class Task(BaseModel):
    id: TaskId
    owner_id: UserId


@tasks.get("/tasks/{task_id}")
async def get(task_id: TaskId) -> Task:
    return await load_task(task_id)
```

```ts
import { TaskId } from "@example/projects";

const task = await api.tasks.get({ taskId: TaskId.parse(params.taskId) });
await api.tasks.get({ taskId: task.id });
// task.ownerId and raw numbers fail type checking.
```

[Export HTTP IDs](22-contracts.md#http-ids) with unique ASCII names starting with an
uppercase letter. Avoid SDK exports and `Record`. Invalid inputs throw `TypeError`.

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

## Problems

Calls throw. Handle declared problems locally and rethrow the rest:

```ts
import { type TasksGetProblem, problemFrom } from "@example/projects";

try {
  return await api.tasks.get({ taskId });
} catch (error) {
  const problem: TasksGetProblem | null = api.tasks.get.problemFrom(error);
  if (!problem) throw error;
  switch (problem.code) {
    case "task_missing":
      return showMissing(problem.taskId);
    case "login_required":
      throw error;
    default:
      return problem satisfies never;
  }
}
```

The local helper returns `null` for transport failures, undeclared problems and
automatic validation or internal errors. Wrap the whole loop for streams.

```ts
const problem = problemFrom(error);
switch (problem?.code) {
  case "home_rejected":
    return show(problem.reason);
  case "device_not_found":
    return show(problem.deviceId);
}
```

`problemFrom(error)` works across HTTP, SSE and WebSockets. Pass a code to narrow:
`problemFrom(error, "login_required")`. See the [error classes](06-codegen.md#errors-in-clients).
