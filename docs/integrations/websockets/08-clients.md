# Contract and clients

For one client with HTTP, SSE and WebSockets, use the [app SDK](../../06-codegen.md).
This page covers the standalone WebSocket clients. Install
`fastapi-canon[codegen]`.

## Generate

Add a target for each client to `fastapi-canon.toml`:

```toml
[codegen]
version = 2
app = "my_api:app"

[codegen.targets.python]
generator = "websockets"
language = "python"
output = "src/tasks_client"
package = "tasks_client"
client-name = "TasksClient"

[codegen.targets.web]
generator = "websockets"
output = "frontend/src/tasks-client"
client-name = "TasksClient"
```

```bash
uv run fastapi-canon generate
uv run fastapi-canon generate --check   # in CI
```

Choose distinct TypeScript names for the client, namespaces, models and runtime
exports. For example, name your settings model `ChatOptions` to keep
`WebSocketOptions` available for the transport.

Do not edit the generated files. For a contract from another service, save it as
`contracts/openrpc.json` next to the configuration and omit `app`. See
[client generation](../../06-codegen.md#run) for targets, offline runs and exit codes.

## Connect and call

```python
from tasks_client import TasksClient

async with TasksClient.connect(base_url="wss://api.example.com") as client:
    task = await client.tasks.create(title="Write docs")
    async with client.tasks.updated() as updates:
        async for update in updates:
            print(update)
```

```ts
await using client = await TasksClient.connect({
  baseUrl: "wss://api.example.com",
});
const task = await client.tasks.create({ title: "Write docs" });
```

Without a context manager, `await TasksClient.connect(...)` returns a client that
you close with `await client.close()`.

In Python, pass `headers=` to authenticate. An async function runs again for each
connection, so it can refresh the token:

```python
async def auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {await tokens.current()}"}


async with TasksClient.connect(headers=auth_headers) as client:
    ...
```

Browsers cannot send headers. Use
[connection tickets](03-connections-and-lifecycle.md#authentication-and-credential-expiry).

## Connection options

| Python | TypeScript | Default | Effect |
| --- | --- | --- | --- |
| `request_timeout_seconds` | `requestTimeoutMs` | 30 seconds | Covers the whole call, including connecting and retries. |
| `lazy` | `lazy` | Off | Open a socket on the first call. |
| `reconnect` | `reconnect` | Off | Recover from a dropped connection. |
| `reconnect_max_attempts` | `reconnectMaxAttempts` | Unlimited | Attempts per outage. |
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
async with TasksClient.connect(reconnect=True, reconnect_max_attempts=5) as client:
    cause = await client.closed
```

`client.state` is `connecting`, `connected`, `reconnecting` or `closed`.
`client.closed` resolves when the client gives up, with the cause, or when you
close it.

| Event | With reconnect enabled |
| --- | --- |
| First connection fails | Fails at once. With `lazy`, retries like a lost connection |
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
const client = await TasksClient.connect({
  reconnect: true,
  onCredentialsExpired: ({ signal }) => renewSession(signal),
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

A contract can route methods to several connections. The client opens all of them, or
each on first use with `lazy=True`. Override the address of one connection by name:

```python
from tasks_client import ConnectionName, TasksClient

async with TasksClient.connect(
    base_url="wss://stage.example.com",
    connections={ConnectionName.MEDIA: "wss://media.stage.example.com/ws"},
) as client:
    ...
```

```ts
const client = await TasksClient.connect({
  baseUrl: "wss://stage.example.com",
  connections: { media: "wss://media.stage.example.com/ws" },
});
```

`client.states` holds the state of each connection.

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
call for its result or error and its `duration` in seconds:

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

Pass a transport or connection map to `with_transports()` or `withTransports()`.
Set `close_transport=False` or `closeTransport: false` for borrowed transports.

Supply `stream_messages()` or `streamMessages(signal)` as an async iterator
of JSON-RPC messages with a `params.streamId`. Start receiving before the open
request with the optional `start_stream_messages()` or `startStreamMessages()`.

[Example clients](../../../examples/websockets/generated_clients)

[Back to documentation](../../04-websockets.md)
