# 26. TypeScript client

[Generate the package](06-codegen.md#one-typescript-package) and import `createClient`.

## Authentication

With cookies in a browser:

```ts
const api = createClient({
  baseUrl: "/",
  credentials: "include",
  auth: { onCredentialsExpired: renewSession },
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
| HTTP and SSE | Requests already in flight share one refresh. GET and HEAD retry once. |
| HTTP started during refresh | Uses current credentials once. A 401 goes straight to the caller. |
| Other HTTP methods | The original 401, unless `auth.allowWriteRetry(...)` returns `true` |
| WebSocket closed with `credentials_expired` | Reconnects after renewal. Returning `false` preserves the close reason. |
| WebSocket handshake refused | Retries once after renewal. Returning `false` preserves the failure. |

The callback can use the same HTTP client. Return `false` to keep the original 401.

```ts
async onCredentialsExpired({ url, signal }) {
  if (url.pathname.endsWith("/auth/login")) return false;
  await api.auth.refresh({ signal });
},
```

Browsers hide why a handshake failed. The callback then gets `confirmed: false`, even when the
server is down, so do not sign the user out on that alone.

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

## HTTP

| Response | Result |
| --- | --- |
| JSON | Declared TypeScript type, without runtime validation |
| Text or download | `string` or `Blob` |
| Empty success | `undefined` |
| Declared redirect | Fetch `Response`. Browsers hide the location and report status `0`. |
| Canon problem | [`ProblemError`](#problems) |
| Other HTTP error response | `HttpError` |
| Undeclared media type or invalid JSON | `ProtocolError` |
| Connection failure | `TransportError` with the original error in `cause` |

Pass `headers`, `signal`, `keepalive` or `cache` for one request:

```ts
await api.sessions.end({ sessionId: id }, { keepalive: true });
```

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

HTTP calls pass it on unchanged. SSE streams throw a `TransportError` with it in `cause`.

For several request media types, pass `body: { contentType, value }`. Uploads accept `File` or
`Blob`.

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

Calls throw. Handle declared problems locally and rethrow authentication failures
for a central handler if your app prefers.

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

`problemFrom(error)` works across HTTP, SSE and WebSockets. Pass a code to narrow
centrally, for example `problemFrom(error, "login_required")`.
See the [error classes](06-codegen.md#errors-in-clients).
