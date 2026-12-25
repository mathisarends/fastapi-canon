# Contract and clients

Install `fastapi-canon[codegen]`. Select WebSockets alone or
[combine transports](../../06-codegen.md) in one SDK.

## Generate

Add a target for each client to `fastapi-canon.toml`:

```toml
[codegen]
version = 2
app = "my_api:app"

[codegen.targets.python]
transports = ["websocket"]
language = "python"
output = "src"
package = "tasks_client"
client-name = "TasksClient"

[codegen.targets.web]
transports = ["websocket"]
output = "frontend/tasks-client"
package-name = "@example/tasks"
client-name = "TasksClient"
```

```bash
uv run fastapi-canon generate
uv run fastapi-canon generate --check   # in CI
```

Install the generated Python package or add `src` to `PYTHONPATH`.
Build the TypeScript package with `pnpm exec tsc -p frontend/tasks-client`
and install it locally.

Do not edit the generated files. For a contract from another service, save it as
`contracts/openrpc.json` next to the configuration and omit `app`. See
[client generation](../../06-codegen.md#run) for targets, offline runs and exit codes.

## Connect and call

```python
from tasks_client import TasksClient

async with TasksClient("https://api.example.com") as client:
    task = await client.tasks.create(title="Write docs")
    async with client.tasks.updated() as updates:
        async for update in updates:
            print(update)
```

```ts
import { createClient } from "@example/tasks";

await using client = createClient({ baseUrl: "https://api.example.com" });
const task = await client.tasks.create({ title: "Write docs" });
```

Clients connect on first use. Outside a context manager, close the client with
`await client.aclose()` in Python or `await client.close()` in TypeScript.
If cancellation interrupts `aclose()`, call it again to await the same cleanup.
Set [credentials](03-connections-and-lifecycle.md#authentication-and-credential-expiry)
through `auth`.

## Connection options

Pass these in `websocket=WebSocketOptions(...)` or `websocket: { ... }`.

| Python | TypeScript | Default | Effect |
| --- | --- | --- | --- |
| `request_timeout_seconds` | `requestTimeoutMs` | 30 seconds | Covers the whole call, including connecting and retries. |
| `reconnect` | `reconnect` | Off | Recover from a dropped connection. |
| `reconnect_max_attempts` | `reconnectMaxAttempts` | Unlimited, 3 with TypeScript auth | Attempts per outage. |
| `retry_attempts` | `retryAttempts` | 0 | Extra attempts per call. |
| `retry_attempt_timeout_seconds` | `retryAttemptTimeoutMs` | None | Limit for each attempt. |
| `stream_queue_size` | `streamQueueSize` | 100 | Pending messages per connection and per consumer. |
| `stream_overflow` | `streamOverflow` | `error` | [Handle slow consumers](02-message-streams.md#resilience-and-slow-consumers). |
| `on_stream_overflow` | `onStreamOverflow` | None | Receive the method, cumulative drop count and queue name. |
| `on_state_change` | `onStateChange` | None | Callback with the connection name, state and error. |
| `middleware` | `middleware` | Empty | [Observe each attempt](#client-middleware-and-per-attempt-outcomes). |

Python options use seconds. TypeScript names ending in `Ms` use milliseconds.

## Cancel a request

Cancel the Python task or abort the TypeScript signal. Other calls on the
connection continue:

```python
call = asyncio.create_task(client.tasks.create(title="Write docs"))
call.cancel()
```

```ts
const controller = new AbortController();
const call = client.tasks.create(
  { title: "Write docs" },
  { signal: controller.signal },
);
controller.abort();
```

The client asks the server to [stop the work](12-protocol.md#request-cancellation),
but the server may already have finished it. For a shorter limit on one Python
call, wrap it in `asyncio.timeout(seconds)`.

## Reconnect

```python
from tasks_client import WebSocketOptions

options = WebSocketOptions(reconnect=True, reconnect_max_attempts=5)
async with TasksClient(base_url, websocket=options) as client:
    tasks = await client.tasks.list()
```

Track each connection with `on_state_change` or `onStateChange`. A
[session](01-methods-and-namespaces.md#session-connections) has its own
`state` and `closed` properties.

| Event | With reconnect enabled |
| --- | --- |
| First connection fails | Retries for shared calls. A session fails at once. |
| Connection lost, or closed with 1001, 1012 or 1013 | Reconnects with increasing delays |
| Closed with 1008 `credentials_expired` | Renews the credentials and reconnects |
| HTTP 401, 403 or 404, or any other policy or protocol close | Stops |

Override the decision with `reconnect_should_retry(error)` or
`reconnectShouldRetry(error)`. Browsers and Node's built-in `WebSocket` hide the HTTP
status and retry a refused handshake. Set a maximum number of attempts there.

Message streams reopen after a reconnect but can miss updates. Pass `on_reopen` or
`onReopen` to [refresh your state](02-message-streams.md#resilience-and-slow-consumers).

TypeScript clients with cookies can renew the session first:

```ts
const client = createClient({
  baseUrl,
  websocket: { reconnect: true },
  auth: { onCredentialsExpired: ({ signal }) => renewSession(signal) },
});
```

It also renews after a refused handshake. With `confirmed: false` the status was
hidden, so the server may only be down. See
[when clients renew](../../26-typescript-client.md#authentication).

## Retry calls

Reconnecting never repeats a call. Enable that separately with `retry_attempts=2`:

| Failure | Retried |
| --- | --- |
| The call was never sent | Yes |
| Timeout or lost connection after sending | Only methods declared [`idempotent=True`](01-methods-and-namespaces.md#idempotent-methods) |
| Server error, invalid response or cancellation | No |
| Message streams | No |

After a lost connection, a retry also needs `reconnect`. The original handler may
still be running during a retry.

## Multiple connections

Override the address of one connection by name.

```python
from tasks_client import ConnectionName, TasksClient, WebSocketOptions

options = WebSocketOptions(
    connections={ConnectionName.MEDIA: "wss://media.stage.example.com/ws"},
)
async with TasksClient("https://stage.example.com", websocket=options) as client:
    ...
```

```ts
const client = createClient({
  baseUrl: "https://stage.example.com",
  websocket: { connections: { media: "wss://media.stage.example.com/ws" } },
});
```

## Keepalive

TypeScript clients ping an idle connection every 30 seconds and treat a missing
answer after 10 seconds as a lost connection. Change this with
`heartbeatIntervalMs` and `heartbeatTimeoutMs`, or disable it with `null`.

Python relies on the keepalive of the `websockets` library. A custom socket
factory must provide its own.

## Errors on the client

A [declared error](07-errors.md#handle-errors-in-generated-clients) raises its own
`ProblemError` class. All other failures share a base class. `ApiError` covers both:

```text
WebSocketError
  WebSocketRemoteError (built-in server errors)
  WebSocketResponseValidationError (also a ProtocolError)
  WebSocketStreamValidationError (Python, also a ProtocolError)
  WebSocketTransportError (also a TransportError)
    WebSocketRequestTimeoutError
    WebSocketConnectionLostError
    WebSocketConnectError
```

```python
from tasks_client import WebSocketConnectionLostError, WebSocketRequestTimeoutError

try:
    await client.tasks.create(title="Write docs")
except WebSocketRequestTimeoutError as error:
    print(f"{error.method} exceeded its {error.timeout_seconds}s timeout")
except WebSocketConnectionLostError as error:
    print(f"Connection lost: {error.code} ({error.close_code}), sent={error.sent}")
```

`sent=False` means that the call never left the client. With `sent=True`, the
server may have executed it. `WebSocketConnectError.permanent` tells you whether
connecting again can help.

## Client middleware and per-attempt outcomes

Middleware wraps every attempt, including retries. Read `call.outcome` after the
call for its result or error and `duration_seconds` or `durationMs`.

```python
from contextlib import asynccontextmanager


class Metrics:
    @asynccontextmanager
    async def request(self, call):
        try:
            yield
        finally:
            record(call.route.method, call.attempt, call.outcome)
```

```typescript
const metrics = {
  async request(call: WebSocketClientCall, next: () => Promise<unknown>) {
    try {
      await next();
    } finally {
      record(call.route.method, call.attempt, call.outcome);
    }
  },
};
```

- The first middleware is the outermost. TypeScript must call `next()` exactly once.
- `call.call_id` / `call.callId` is the same for all retries of one call.
- Change `call.params` only before the call runs.
- Use `call.metadata` for [tracing](09-observability.md#per-request-trace-context),
  not for business data.

## Custom transports

Inject a `ClientTransport` or a map keyed by connection name.

```python
from tasks_client import WebSocketAdapter

async with TasksClient(base_url, websocket=WebSocketAdapter(transports=fake)) as api:
    await api.tasks.list()
```

In TypeScript, pass `websocket: { transports: fake }`. Sessions share one reader
per transport. To close adapters with the client, set `close_transport=True` or
`closeTransport: true`.

Use a socket factory for session reconnects, connection state callbacks, fresh
connections or built-in authentication.

Supply `stream_messages()` or `streamMessages(signal)` as an async iterator
of JSON-RPC messages with a `params.streamId`. Start receiving before the open
request with the optional `start_stream_messages()` or `startStreamMessages()`.

[Example clients](../../../examples/websockets/generated_clients)

[Back to documentation](../../04-websockets.md)
