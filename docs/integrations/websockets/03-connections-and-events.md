# Connections and lifecycle

`Connection` is available as an injected dependency in methods and streams.
Use it to inspect connection metadata or close an accepted connection. Perform
authentication in the hosting framework before calling fastapi_canon.websockets.

```python
from collections.abc import AsyncIterator

from fastapi_canon import APIRouter, Inject, WebSocketChannel
from fastapi_canon.websockets import Connection
from pydantic import BaseModel

tasks = WebSocketChannel(namespace="tasks")
router = APIRouter()
```

Headers are case-insensitive. `Connection` also exposes `endpoint`, `path`,
`path_params`, `query_params`, `subprotocols`, `client`, `closed`, `close_code`,
`raw_close_code`, and `close_reason`. `close_code` is always a
`RpcConnectionClose` value; unknown peer codes become `OTHER` and remain
available as `raw_close_code`. Connection-scope finalizers can inspect these
fields to log why a socket ended.

Inject it like any other server-side dependency:

```python
@tasks.method()
async def connection_path(connection: Inject[Connection]) -> str:
    return connection.path
```

After acceptance, injected code can close the live connection:

```python
from fastapi_canon.websockets import Connection, RpcConnectionClose


@tasks.method()
async def sign_out(connection: Inject[Connection]) -> None:
    await connection.close(RpcConnectionClose.NORMAL, reason="Signed out")
```

A `NORMAL` or `SHUTDOWN` close first sends the responses and notifications
already queued for the connection, within `Limits.send_timeout_seconds` in total.
Other close codes close at once. Requests still running are cancelled, so their
responses are not sent.

## Map failures to rejections

A `before_accept` hook or context function can refuse a connection.
A binary stream handler can also end the connection. Declare
the [error bindings](07-errors.md#bind-domain-exceptions) of such failures in
`rejects=` when mounting the channel. Each binding names the `RpcRejection` its
exception becomes:

```python
from fastapi_canon.websockets import RpcErrorBinding, RpcRejection

session_expired = RpcErrorBinding(SessionExpired, rejection=RpcRejection.UNAUTHORIZED)
session_not_found = RpcErrorBinding(SessionNotFound, rejection=RpcRejection.NOT_FOUND)

router.include_channel(
    session_events,
    path="/sessions/{session_id}/events",
    rejects=[session_expired, session_not_found],
)
```

The binding's message becomes the rejection reason, so a denied handshake
answers 404 with `Session not found` rather than the exception text. The same
binding can also appear in a method's `raises=`, where it answers calls with
the `session_not_found` error.

`rejects=` and a socket's `closes=` also accept a declared `Error`, so HTTP and
connection admission share one declaration. Its status names the rejection
(401, 403, 404 or 503) and its title is the reason:

```python
from fastapi_canon import Error

session_not_found = Error(error=SessionNotFound, status=404, code="session_not_found")

router.include_channel(
    session_events,
    path="/sessions/{session_id}/events",
    rejects=[session_not_found],
)
```

An `Error` with another status is refused at declaration; bind it with
`RpcErrorBinding(..., rejection=...)`.

`include_channel`, the socket decorators and `RpcTestClient` accept `rejections=` for call-specific policies: a mapping from
exception types to `RpcRejection` values, using the exception text as reason,
or a callable that returns an `RpcReject` or `None`:

```python
from fastapi_canon.websockets import RpcReject, RpcRejection


def reject(error: Exception) -> RpcReject | None:
    if isinstance(error, TaskAccessDenied):
        return RpcReject(RpcRejection.FORBIDDEN, "Access denied")
    return None
```

A failure is looked up in the call's policy first, then the endpoint's
`rejects=`, then the service's; the first one that maps it wins, and a callable
returning `None` passes it on. More specific levels therefore add or override
mappings without repeating the others.

The connection state decides what a rejection becomes:

| Failure | Result |
|---|---|
| `before_accept` hook, before the handshake | Handshake rejected (with the FastAPI adapter, an HTTP status such as 403 or 404) |
| Binary stream handler, after the handshake | Close with 1008 (`UNAUTHORIZED`, `FORBIDDEN`, `NOT_FOUND`), 1002, 1013, or 1011 |
| JSON-RPC method | Unaffected; methods answer with JSON-RPC errors |

Raising `RpcReject` directly has the same effect without a mapping. Failures
the mapping does not cover keep their previous behavior.

## Instrument requests and connections

Register `Middleware` on a service or endpoint. Request and connection scopes
carry their final outcomes before teardown, and application state belongs to the
middleware instance:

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

Scope failures are logged without replacing the serving error. `Middleware`
provides no-op scopes and live activity callbacks; `RpcMiddlewareLike` supports
structural lifecycle implementations. Requests expose `scope.request.connection`
for socket calls and `None` for a standalone server. The callbacks
`notification_sent(name, size)`, `stream_frame_sent(connection, size)`,
`stream_frame_received(connection, size)`, and `slow_consumer_closed(connection)`
report live activity and backpressure; size counts bytes. Use lifecycle scopes
for completion rather than separate start/finish or connection-close callbacks.
See [Observability](09-observability.md) for timing, failure policy, and OTel setup.

## Runtime limits

Configure per-connection backpressure and message limits with `Limits`:

```python
from fastapi_canon.websockets import Limits

limits = Limits(
    max_concurrency=16,
    max_queue_size=64,
    max_message_bytes=512_000,
)
```

`max_concurrency` bounds in-flight calls, `max_pending_requests` bounds calls
that are running or waiting for a slot (further calls are answered with a
`pending_limit` error), `max_queue_size` bounds the outgoing queue,
and `max_message_bytes` rejects oversized incoming frames. Calls on one connection may finish out of order; set concurrency to
`1` when strict arrival order is required. Pass `None` only when intentionally
disabling the byte limit.

[Back to documentation](../../04-websockets.md)
## Draining connections

Pass one `RpcDrain()` instance as `include_channel(..., drain=drain)` to every
endpoint that should shut down together. `await drain.drain(timeout_seconds=30)` is
idempotent and permanently moves that coordinator into shutdown. The first
call chooses the budget; cancellation of a caller waiting for drain does not
cancel the shared drain. `draining` and `connection_count` expose its state.

New connections are unavailable (WebSocket 1013; adapters may deny the handshake
with HTTP 503). New ordinary calls on accepted sockets receive the built-in
`server_shutting_down` error. Pings and cancellation controls remain usable
while admitted requests finish. Active
message streams and dedicated binary streams and sockets may
finish naturally until the grace deadline; unfinished work is cancelled.

The final tenth of the timeout is reserved for cooperative cleanup. Admitted
responses and the outgoing queue flush during the first nine tenths; a blocked
flush cannot extend the total budget. Connections close with
`RpcConnectionClose.SERVICE_RESTART` (1012), which middleware also sees.
Existing disconnect or explicit-close causes are preserved during races.
Handlers, dependency exits, and middleware cleanup must cooperate with cancellation;
if cleanup exceeds the final deadline, drain returns, cancels it again, and logs
the outstanding cleanup. Python cannot forcibly terminate cancellation-resistant
application code. Create a fresh coordinator for a new service lifetime.

Generated reconnect policies already treat 1001, 1012, and 1013 as transient.
The request error is a remote error and is not automatically replayed. Client
operation signatures and defaults are unchanged by server drain support.

## Authentication and credential expiry

Use [access gates](../../05-composition.md#access-gates) to verify credentials.
In the [authenticated example](../../../examples/websockets/authenticated.py),
`signed_in` returns the login used by the expiry timer and RPC handlers.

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

The synchronous selector returns a finite Unix timestamp in seconds. A past
deadline raises the declared 401 exception with no arguments. A successful
login starts the connection timer, even when the first authentication happens
on a protected method or subscription. The earliest deadline wins. This option
only affects WebSockets. Validate credentials in the authenticator for HTTP.

For a separate deadline, return `ConnectionExpiry` from a mount's `context=`.
For a custom handshake on `CanonWebSocketRouter`, `before_accept` can supply
several values at once.

```python
from fastapi_canon.websockets import ConnectionExpiry, Handshake


async def authenticate(handshake: Handshake):
    identity = await verify_bearer(handshake.headers.get("authorization"))
    return {
        Identity: identity,
        ConnectionExpiry: ConnectionExpiry(identity.expires_at),
    }
```

`Identity` and `verify_bearer` are application types/functions. Raise `RpcReject`
with unauthorized/forbidden when authentication fails. Never include the token
in its reason. After acceptance, the runtime
converts the remaining wall-clock duration once to the event loop's monotonic
clock. Past timestamps expire immediately; later wall-clock adjustments do not
move that timer. In an injected `Connection`, use `connection.expire_at(ts)`
or assign `connection.expires_at`; `None` removes the timer. Changing it replaces
the previous timer, and disconnect cancels it. Renewal requires your application
to verify renewed authorization before extending the expiry.

All endpoint types close with policy violation (1008) and the exact reason
`credentials_expired`. Both SDK reconnect policies narrowly recognize that pair
as transient. Other policy reasons stay terminal. For immediate revocation,
`await connection.close(RpcConnectionClose.POLICY_VIOLATION,
reason="credentials_revoked")` closes with a terminal reason. Your application
can call it after a revocation event or identity check; fastapi_canon.websockets does not maintain
an identity/revocation registry. Close reasons and middleware state contain the
constant reason, never credentials.

Python/server-to-server clients can use an async `headers` factory:

```python
async def headers():
    return {"Authorization": f"Bearer {await credentials.refresh()}"}


connection = ApiClient.connect(
    headers=headers,
    reconnect=True,
    reconnect_max_attempts=3,
)
```

It runs again for each connection attempt and new dedicated socket. Refresh with
async I/O, or offload blocking credential work rather than blocking the loop.
Visible handshake 401/403 or ordinary 1008 rejection terminates recovery.

Browser WebSockets accept a URL and subprotocols, not custom authorization
headers. Obtain a short-lived, preferably single-use connection ticket through
your authenticated HTTPS API, then use the TypeScript `credentials` provider:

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

The provider receives a copy of the URL and an attempt AbortSignal; it runs for
every RPC handshake/reconnect, and for newly opened binary streams and sockets. Only
RPC sockets reconnect automatically. It can return replacement `url` and/or
`subprotocols`; omitted fields retain the resolved endpoint. Pool attempt/call
timeouts also bound refresh waiting. Honor the signal to stop your own I/O;
late provider results cannot open a socket after pool close. Direct
`WebSocketTransport.open()` also accepts `credentials`, but callers must supply
their own opening deadline/signal.

When TypeScript `connect()` has a provider and no explicit reconnect attempt
limit, recovery permits three connection attempts. Browser handshake errors may
hide HTTP status, so this finite default prevents rejected refresh from looping
indefinitely. Visible 401/403/404 or generic 1008 still terminates immediately.
`reconnectMaxAttempts` overrides the budget; `null` deliberately removes it.
Without a provider, existing reconnect defaults are unchanged. Request retry is
separate: refreshing a socket never implies replaying a sent operation.

Use `wss://` in production. Query tickets can appear in proxy/access logs; redact
query credentials and URL telemetry, keep tickets short-lived, and avoid putting
long-lived bearer credentials in the URL. Cookie authentication needs an exact
Origin allowlist and explicit cross-site connection controls, plus suitable
Secure/HttpOnly/SameSite cookie policy. Cookie presence alone does not authorize
the initiating origin. Subprotocol credential carriers must use legal HTTP token
syntax (for example base64url without padding), retain the actual RPC protocol in
the offered list, and let the server negotiate that protocol; do not echo a secret
carrier as the selected protocol. These requirements follow the
[WebSocket handshake rules](https://www.rfc-editor.org/rfc/rfc6455#section-4.1)
and [OWASP WebSocket guidance](https://cheatsheetseries.owasp.org/cheatsheets/WebSocket_Security_Cheat_Sheet.html).

Normalized SDK connect-error messages do not copy raw exception strings or URLs.
Original `cause` / `__cause__` remains available, and third-party exceptions or
peer-supplied reasons can contain sensitive data: log safe class/status/code
fields and apply redaction before exporting diagnostic causes or state errors.
Regenerate TypeScript clients for the provider API; Python header signatures
remain compatible. Expiry and revocation are opt-in server policies.
