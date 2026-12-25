# Connections and lifecycle

Inject `Connection` in a method or message stream to read connection metadata or to close
the connection.

```python
from fastapi_canon import Inject, Router
from fastapi_canon.websockets import Connection

tasks = Router(namespace="tasks")


@tasks.ws.method()
async def connection_path(connection: Inject[Connection]) -> str:
    return connection.path
```

It also has `headers`, `path_params`, `query_params`, `client`, `closed`,
`close_code` and `close_reason`. Close the connection with a code and reason:

```python
from fastapi_canon.websockets import Connection, ConnectionClose


@tasks.ws.method()
async def sign_out(connection: Inject[Connection]) -> None:
    await connection.close(ConnectionClose.NORMAL, reason="Signed out")
```

`NORMAL` and `SHUTDOWN` send queued responses first. Other codes close at once.
Running requests are cancelled.

## Report connection failures

Declare failures with `raises=`, like on an HTTP route. Raise the domain exception in
a gate, a dependency or the handler:

```python
from fastapi_canon import Error, Inject, Router, WebSocket, gate

session_not_found = Error(error=SessionNotFound, status=404, code="session_not_found")


@gate(raises=[session_not_found])
async def open_session(session_id: str, sessions: Inject[Sessions]) -> Session:
    return await sessions.open(session_id)


session_events = Router(
    prefix="/sessions/{session_id}",
    websocket=WebSocket("/events", requires=open_session),
    include=[tasks],
)
```

The moment of the failure decides what the client receives:

| Failure | Client receives |
| --- | --- |
| Before acceptance | The HTTP status with [Problem Details](../../02-errors.md) |
| WebSocket call or message stream | A [JSON-RPC error](07-errors.md) with the problem |
| Socket or binary stream after acceptance | A close with `code` as the reason |

| Status | Close code |
| --- | --- |
| 429, 503 | 1013 |
| Other server errors | 1011 |
| Other client errors | 1008 |

Undeclared exceptions are logged. They answer the handshake with 500 or close the
connection with 1011.

## Instrument requests and connections

Subclass `Middleware` to log or measure requests and connections. The outcome is
available when the block ends:

```python
from contextlib import asynccontextmanager

from fastapi_canon import Composition, Feature, WebSocket
from fastapi_canon.websockets import Middleware


class GatewayMetrics(Middleware):
    @asynccontextmanager
    async def request(self, scope):
        logger.info("websocket started method=%s", scope.request.method)
        try:
            yield
        finally:
            logger.info(
                "websocket method=%s id=%s duration=%f result=%s",
                scope.request.method,
                scope.request.request_id,
                scope.outcome.duration_seconds,
                scope.outcome.code or "ok",
            )

    @asynccontextmanager
    async def connection(self, scope):
        try:
            yield
        finally:
            logger.info("websocket disconnected code=%s", scope.outcome.close_code)

    async def connection_opened(self, connection):
        logger.info("websocket connected endpoint=%s", connection.endpoint)


composition = Composition(
    features=[Feature(name="tasks", routers=[tasks])],
    websocket=WebSocket(middleware=[GatewayMetrics()]),
)
```

Errors in middleware are logged and do not affect the request. See
[Observability](09-observability.md) for all hooks and for OpenTelemetry.

## Runtime limits

Limits apply to each connection:

```python
from fastapi_canon.websockets import Limits

limits = Limits(
    max_concurrency=16,
    max_queue_size=64,
    max_message_bytes=512_000,
)
```

| Limit | Default | Bounds |
| --- | --- | --- |
| `max_concurrency` | 32 | Calls running at the same time. Use `1` to keep their order. |
| `max_pending_requests` | 1024 | Calls running or waiting. More get `pending_limit`. |
| `max_streams` | 100 | Active message streams |
| `max_queue_size` | 128 | Queued messages |
| `max_message_bytes` | 1 MiB | Size of an incoming message. `None` disables it. |
| `send_timeout_seconds` | 10 | Time to send a message to a slow client |
| `request_timeout_seconds` | None | [Duration of a call](01-methods-and-namespaces.md#request-deadlines) |

## Draining connections

A `Composition` closes its WebSocket connections when the app shuts down. To let
running calls finish, inject its `Drain` with `Inject[Drain]` and call
`await drain.drain(timeout_seconds=30)` before the server stops:

1. New connections and new calls are rejected.
2. Running calls and message streams may finish until the deadline.
3. The rest is cancelled, and connections close with 1012. Clients with reconnect
   enabled then connect to another instance.

See [how to trigger it](13-deployment-and-testing.md#drain-before-stopping-an-asgi-server).

## Authentication and credential expiry

Verify credentials with an [access gate](../../05-composition.md#access-gates). Add
`expires_at=` to close the connection when the login expires:

```python
from fastapi_canon import Error, Inject, Router, WebSocket, authenticated
from starlette.requests import HTTPConnection


@authenticated(
    denied=Error(error=Unauthenticated, status=401, code="login_required"),
    expires_at=lambda login: login.expires_at,
)
async def signed_in(connection: HTTPConnection, sessions: Inject[Sessions]) -> Login:
    login = sessions.values.get(connection.cookies.get("session", ""))
    if login is None:
        raise Unauthenticated()
    return login


account = Router(
    namespace="account",
    websocket=WebSocket("/ws", requires=[trusted_origin, signed_in]),
)
```

`expires_at` returns a Unix timestamp in seconds. It only affects WebSockets, so
check the expiry yourself for HTTP. The
[authenticated example](../../../examples/websockets/authenticated.py) is complete.

| Task | Use |
| --- | --- |
| Set a deadline in a handler | `connection.expire_at(timestamp)` |
| Extend the deadline | `connection.expire_at(timestamp)` after you verified the renewal |
| Revoke access now | `connection.close(ConnectionClose.POLICY_VIOLATION, reason="credentials_revoked")` |

An expired connection closes with 1008 and the reason `credentials_expired`.
Generated clients with `reconnect` then renew their credentials. They treat any
other 1008 as final.

### Refresh credentials in Python

```python
from my_sdk import ApiClient, AuthContext, ClientAuth, WebSocketOptions


async def headers(context: AuthContext) -> dict[str, str]:
    return {"Authorization": f"Bearer {await credentials.current()}"}


async def renew(context: AuthContext) -> None:
    await credentials.refresh()


auth = ClientAuth(get_credentials=headers, on_credentials_expired=renew)
options = WebSocketOptions(reconnect=True, reconnect_max_attempts=3)
async with ApiClient(base_url, auth=auth, websocket=options) as client:
    await client.ping()
```

The client requests headers for each new connection.

### Refresh credentials in the browser

Browsers cannot set headers on a WebSocket. Fetch a short-lived, single-use ticket
over HTTPS and add it to the URL:

```typescript
const client = createClient({
  baseUrl,
  websocket: { reconnect: true },
  auth: {
    async getCredentials({ transport, signal }) {
      if (transport !== "websocket") return {};
      return { query: { ticket: await fetchConnectionTicket({ signal }) } };
    },
  },
});
```

With `auth`, the TypeScript client stops after three failed attempts unless you
set `websocket.reconnectMaxAttempts`.

### Security checklist

- Use `wss://` in production.
- With cookies, allow only exact Origins
  [in a gate](../../05-composition.md#trusted-origins) and set `Secure`, `HttpOnly` and
  `SameSite`. A cookie alone does not prove which site opened the connection.
- Remove tickets from proxy and access logs. Never put a long-lived token in a URL.
- Never put credentials in a close reason or error detail.
- Redact the original exceptions of client errors before you log them.

See the [OWASP WebSocket guidance](https://cheatsheetseries.owasp.org/cheatsheets/WebSocket_Security_Cheat_Sheet.html).

[Back to documentation](../../04-websockets.md)
