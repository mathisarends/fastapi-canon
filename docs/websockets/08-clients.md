# WebSocket clients

## Generate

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

See [client generation](../06-codegen.md) for all options.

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

Clients connect on first use. Outside a context manager, call `await client.aclose()` or
`await client.close()`.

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

## Cancel a request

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

The server may already have finished the work.

## Reconnect

```python
from tasks_client import WebSocketOptions

options = WebSocketOptions(reconnect=True, reconnect_max_attempts=5)
async with TasksClient(base_url, websocket=options) as client:
    tasks = await client.tasks.list()
```

| Event | With reconnect enabled |
| --- | --- |
| First connection fails | Retries for shared calls. A session fails at once. |
| Connection lost, or closed with 1001, 1012 or 1013 | Reconnects with increasing delays |
| Closed with 1008 `credentials_expired` | Renews the credentials and reconnects |
| HTTP 401 | Tries configured renewal once |
| Renewal fails | Stops with a `WebSocketConnectError` that preserves the callback error |
| HTTP 403 or 404, or any other policy or protocol close | Stops |

Override the decision with `reconnect_should_retry` or `reconnectShouldRetry`. Browsers hide the
HTTP status, so set a maximum there.

Check [`error.renewal`](../15-authentication.md#credential-renewal) on handshake errors and on the
error passed to `on_state_change` or `onStateChange` when reconnection stops.

```ts
const client = createClient({
  baseUrl,
  websocket: { reconnect: true },
  auth: { onCredentialsExpired: ({ client, signal }) => client.auth.refresh({ signal }) },
});
```

## Retry calls

Reconnecting never repeats a call. Enable that with `retry_attempts=2`:

| Failure | Retried |
| --- | --- |
| The call was never sent | Yes |
| Timeout or lost connection after sending | Only methods declared [`idempotent=True`](01-methods-and-namespaces.md#idempotent-methods) |
| Server error, invalid response or cancellation | No |
| Message streams | No |

## Multiple connections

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

Keep path variables in the URL, for example `wss://media.stage.example.com/{project_id}/ws`.

## Keepalive

TypeScript pings an idle connection every 30 seconds. Change it with `heartbeatIntervalMs` and
`heartbeatTimeoutMs`. Python relies on the `websockets` library.

## Errors on the client

A [declared error](07-errors.md#handle-errors-in-generated-clients) raises its own `ProblemError`
class. Other failures:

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

`sent=False` means the call never left the client.

## Client middleware and per-attempt outcomes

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

Middleware wraps every attempt. `call.call_id` or `call.callId` is the same for all retries.

## Custom transports

Inject a `ClientTransport`, or a map keyed by connection name:

```python
from tasks_client import WebSocketAdapter

async with TasksClient(base_url, websocket=WebSocketAdapter(transports=fake)) as api:
    await api.tasks.list()
```

For session reconnects and authentication, use `socket_factory=` instead.

Runnable: [example clients](../../examples/websockets/generated_clients)

[Back to documentation](../04-websockets.md)
