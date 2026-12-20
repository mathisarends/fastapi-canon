# Connections and lifecycle

Inject `Connection` in a method or stream to read connection metadata or to close
the connection.

```python
from fastapi_canon import APIRouter, Inject, WebSocketChannel
from fastapi_canon.websockets import Connection

tasks = WebSocketChannel(namespace="tasks")
router = APIRouter()


@tasks.method()
async def connection_path(connection: Inject[Connection]) -> str:
    return connection.path
```

It also has `headers`, `path_params`, `query_params`, `client`, `closed`,
`close_code` and `close_reason`. Close the connection with a code and reason:

```python
from fastapi_canon.websockets import Connection, RpcConnectionClose


@tasks.method()
async def sign_out(connection: Inject[Connection]) -> None:
    await connection.close(RpcConnectionClose.NORMAL, reason="Signed out")
```

`NORMAL` and `SHUTDOWN` send queued responses first. Other codes close at once.
Running requests are cancelled.

## Map failures to rejections

Use `rejects=` when a context function can fail. It turns the exception into a
rejected handshake. A declared `Error` with status 401, 403, 404 or 503 works for
HTTP and WebSockets:

```python
from fastapi_canon import Error

session_not_found = Error(error=SessionNotFound, status=404, code="session_not_found")

router.include_channel(
    session_events,
    path="/sessions/{session_id}/events",
    rejects=[session_not_found],
)
```

The title becomes the reason that the client sees. For other failures, bind an
[`RpcErrorBinding`](07-errors.md#bind-domain-exceptions) with `rejection=`:

```python
from fastapi_canon.websockets import RpcErrorBinding, RpcRejection

session_expired = RpcErrorBinding(SessionExpired, rejection=RpcRejection.UNAUTHORIZED)
```

To decide in code, pass a function as `rejections=`. Return `None` to leave a failure
to `rejects=`:

```python
from fastapi_canon.websockets import RpcReject, RpcRejection


def reject(error: Exception) -> RpcReject | None:
    if isinstance(error, TaskAccessDenied):
        return RpcReject(RpcRejection.FORBIDDEN, "Access denied")
    return None
```

The result depends on when the failure happens:

| Failure | Result |
|---|---|
| `before_accept` hook, before the handshake | Handshake rejected (with the FastAPI adapter, an HTTP status such as 403 or 404) |
| Binary stream handler, after the handshake | Close with 1008 (`UNAUTHORIZED`, `FORBIDDEN`, `NOT_FOUND`), 1002, 1013, or 1011 |
| JSON-RPC method | Unaffected; methods answer with JSON-RPC errors |

You can also raise `RpcReject` yourself.

## Instrument requests and connections

Subclass `Middleware` to log or measure requests and connections. The outcome is
available when the block ends:

```python
from contextlib import asynccontextmanager

from fastapi_canon.websockets import Middleware, RpcSuccess


class GatewayMetrics(Middleware):
    @asynccontextmanager
    async def request(self, scope):
        logger.info("rpc started method=%s", scope.request.method)
        try:
            yield
        finally:
            logger.info(
                "rpc method=%s id=%s duration=%f success=%s",
                scope.request.method,
                scope.request.request_id,
                scope.outcome.duration_seconds,
                isinstance(scope.outcome.response, RpcSuccess),
            )

    @asynccontextmanager
    async def connection(self, scope):
        try:
            yield
        finally:
            logger.info("rpc disconnected code=%s", scope.outcome.close_code)

    async def connection_opened(self, connection):
        logger.info("rpc connected endpoint=%s", connection.endpoint)


router.include_channel(tasks, path="/rpc", middleware=[GatewayMetrics()])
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
| `request_timeout_seconds` | None | [Duration of a call](01-services.md#request-deadlines) |

## Draining connections

Pass one `RpcDrain()` as `include_channel(..., drain=drain)` to every endpoint that
shuts down together. Then call `await drain.drain(timeout_seconds=30)` before the
server stops:

1. New connections and new calls are rejected.
2. Running calls and streams may finish until the deadline.
3. The rest is cancelled, and connections close with 1012. Clients with reconnect
   enabled then connect to another instance.

Create a new `RpcDrain` for each application start. See
[how to trigger it](13-transports.md#drain-before-stopping-an-asgi-server).

## Authentication and credential expiry

Verify credentials with an [access gate](../../05-composition.md#access-gates). Add
`expires_at=` to close the connection when the login expires:

```python
from fastapi_canon import APIRouter, Error, Inject, authenticated
from starlette.requests import HTTPConnection


@authenticated(
    error=Error(error=Unauthenticated, status=401, code="login_required"),
    expires_at=lambda login: login.expires_at,
)
async def signed_in(connection: HTTPConnection, sessions: Inject[Sessions]) -> Login:
    login = sessions.values.get(connection.cookies.get("session", ""))
    if login is None:
        raise Unauthenticated()
    return login


router = APIRouter(requires=[trusted_origin, signed_in])
```

`expires_at` returns a Unix timestamp in seconds. It only affects WebSockets, so
check the expiry yourself for HTTP. The
[authenticated example](../../../examples/websockets/authenticated.py) is complete.

| Task | Use |
| --- | --- |
| Set a deadline without a gate | Return `ConnectionExpiry` from the mount's `context=` |
| Extend the deadline | `connection.expire_at(timestamp)` after you verified the renewal |
| Revoke access now | `connection.close(RpcConnectionClose.POLICY_VIOLATION, reason="credentials_revoked")` |

An expired connection closes with 1008 and the reason `credentials_expired`.
Generated clients with `reconnect` then renew their credentials. They treat any
other 1008 as final.

### Refresh credentials in Python

```python
async def headers():
    return {"Authorization": f"Bearer {await credentials.refresh()}"}


connection = ApiClient.connect(
    headers=headers,
    reconnect=True,
    reconnect_max_attempts=3,
)
```

The function runs for every new connection.

### Refresh credentials in the browser

Browsers cannot set headers on a WebSocket. Fetch a short-lived, single-use ticket
over HTTPS and add it to the URL:

```typescript
const client = await ApiClient.connect({
  reconnect: true,
  credentials: async ({ url, subprotocols }, signal) => {
    const ticket = await fetchConnectionTicket({ signal });
    const authenticated = new URL(url);
    authenticated.searchParams.set("ticket", ticket);
    return { url: authenticated, subprotocols };
  },
});
```

With `credentials`, the client stops after three failed attempts unless you set
`reconnectMaxAttempts`.

### Security checklist

- Use `wss://` in production.
- With cookies, allow only exact Origins and set `Secure`, `HttpOnly` and
  `SameSite`. A cookie alone does not prove which site opened the connection.
- Remove tickets from proxy and access logs. Never put a long-lived token in a URL.
- Never put credentials in a close reason or rejection message.
- Redact the original exceptions of client errors before you log them.

See the [OWASP WebSocket guidance](https://cheatsheetseries.owasp.org/cheatsheets/WebSocket_Security_Cheat_Sheet.html).

[Back to documentation](../../04-websockets.md)
