# Middleware and OpenTelemetry

Canon can trace and measure every WebSocket call, connection, message stream and binary stream. Use the built-in
OpenTelemetry support or write your own middleware.

## Enable OpenTelemetry

```bash
uv add "fastapi-canon[otel]~=0.47.0"
```

[Add `Telemetry`](../../10-observability.md) to `Composition`, and Canon instruments
all WebSockets with it.

To configure a single connection yourself, pass `middleware=`:

```python
from collections.abc import AsyncIterator

from fastapi_canon import Router
from fastapi_canon.integrations.opentelemetry import Telemetry

router = Router(prefix="/media", namespace="media")


@router.stream(
    "/frames",
    media_type="application/octet-stream",
    middleware=[Telemetry().websocket_middleware(connection_spans=True)],
)
async def frames() -> AsyncIterator[bytes]:
    yield b"frame"
```

`WebSocket(...)` takes the same option. The connection uses the app's
tracer and meter, including providers from an SDK factory. Supply a provider
on the connection to override that signal.

## Configure signals and providers

Without app instrumentation, `Telemetry()` uses global providers.
Pass SDK factories to the app's `Telemetry`.

```python
from fastapi_canon.integrations.opentelemetry import SdkProviders

telemetry = Telemetry(
    sdk=SdkProviders(tracer_provider=tracer, meter_provider=meter),
    tracing=True,
    metrics=True,
)
middleware = telemetry.websocket_middleware(
    connection_spans=False,
    propagate_baggage=False,
    record_exceptions=False,
    exclude=None,
)
```

| What | Span |
| --- | --- |
| WebSocket call, notification or message stream open | `SERVER`, linked to the connection |
| Binary stream | `INTERNAL`, for its whole lifetime |
| Connection | None, unless `connection_spans=True` |

Each call starts its own trace, so you see it before the socket closes. If the client
sends [trace context](#per-request-trace-context), the call joins that trace.
Spans carry the full route template, including the `Composition` prefix, in
`canon.websocket.route`.

Canon never records payloads, header values, path values or query strings.
`record_exceptions=True` adds exception messages and stack traces. To skip an
operation, return `True` from `exclude`, which receives its scope.

## Metrics

Durations are in seconds.

| Instrument | Measurement |
| --- | --- |
| `canon.websocket.calls` | Completed calls, including error and cancellation outcomes |
| `canon.websocket.calls.active` | Calls executing now |
| `canon.websocket.calls.duration` | Call duration, excluding the concurrency queue and socket delivery |
| `canon.websocket.connections` | Accepted connections and rejected or failed handshakes |
| `canon.websocket.connections.active` | Accepted connections currently open |
| `canon.websocket.connections.duration` | Accepted connection lifetime |
| `canon.websocket.streams` | Completed binary stream operations by close category |
| `canon.websocket.streams.active` | Binary streams executing now |
| `canon.websocket.streams.duration` | Binary stream duration |
| `canon.websocket.stream.frames` | Binary stream frames and socket messages, split by `inbound` and `outbound` |
| `canon.websocket.stream.bytes` | Their bytes in each direction |
| `canon.websocket.notifications` | Outgoing notification count by registered operation |
| `canon.websocket.slow_consumers` | JSON-RPC slow-consumer closures |

Frame counters update while a binary stream or socket runs, so use them to watch long
ones. A binary stream's span appears only when it ends.

## Write middleware

Subclass `Middleware` and override the hooks you need:

```python
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi_canon.websockets import Middleware, StreamOutcome, StreamScope

logger = logging.getLogger(__name__)


class StreamTiming(Middleware):
    @asynccontextmanager
    async def stream(self, scope: StreamScope) -> AsyncGenerator[None, None]:
        try:
            yield
        finally:
            outcome: StreamOutcome | None = scope.outcome
            if outcome is not None:
                logger.info(
                    "stream=%s duration=%s close=%s",
                    scope.endpoint.stream.name,
                    outcome.duration_seconds,
                    outcome.close_code,
                )
```

| Hook | `scope.outcome` after `yield` | Wraps |
| --- | --- | --- |
| `connection(scope: ConnectionScope)` | `ConnectionOutcome` | Handshake through cleanup |
| `request(scope: RequestScope)` | `RequestOutcome` | Call, notification or message stream open |
| `stream(scope: StreamScope)` | `StreamOutcome` | Binary stream |

Four callbacks report live activity: `notification_sent`, `stream_frame_sent`,
`stream_frame_received` and `slow_consumer_closed`. Sockets have no scope of their own.
Their messages, text included, report as stream frames.

- Read `scope.outcome` after `yield`. It has the duration, result and error. A failed
  call has the error's `code`.
- Keep state in local variables or in the scope, because calls run in parallel.
- The first middleware in the list is the outermost.
- Errors in middleware are logged. Middleware cannot change a response.

## Observe generated-client calls

Generated clients have their own
[middleware](08-clients.md#client-middleware-and-per-attempt-outcomes). Log only the
method, server, attempt and error class. Params and error causes can contain
sensitive data.

## Per-request trace context

The client middleware below continues a trace on the server. It sends the trace in a
`meta` object next to `params`:

```json
{
  "jsonrpc": "2.0",
  "id": 42,
  "method": "tasks.list",
  "meta": {
    "traceparent": "00-11111111111111111111111111111111-2222222222222222-01",
    "tracestate": "vendor=value"
  }
}
```

- Allowed keys are `traceparent`, `tracestate` and `baggage`, with string values.
- The whole object can have up to 4096 bytes. Invalid metadata is rejected with
  `invalid_request`.
- Middleware reads it from `scope.metadata`. Handlers never see it as a parameter.

Regenerate the clients after upgrading the server. Clients from older contracts
refuse to send metadata.

### Python client recipe

Configure OpenTelemetry in your application and pass the middleware with
`connect(middleware=[Tracing()])`. Replace `my_client` with your package:

```python
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from opentelemetry import propagate, trace
from opentelemetry.trace import SpanKind, StatusCode

from my_client import WebSocketClientCall

tracer = trace.get_tracer("my-client")


class Tracing:
    @asynccontextmanager
    async def request(self, call: WebSocketClientCall) -> AsyncGenerator[None, None]:
        with tracer.start_as_current_span(
            call.route.method, kind=SpanKind.CLIENT
        ) as span:
            carrier: dict[str, str] = {}
            propagate.inject(carrier)
            call.metadata.update(
                {
                    key: value
                    for key, value in carrier.items()
                    if key in ("traceparent", "tracestate")
                }
            )
            try:
                yield
            finally:
                if call.outcome is not None and call.outcome.error is not None:
                    span.set_status(StatusCode.ERROR)
```

Each retry gets its own span.

### TypeScript client recipe

Configure the OpenTelemetry API with a W3C propagator and a context manager:

```ts
import { context, propagation } from "@opentelemetry/api";
import { createClient, type WebSocketClientMiddleware } from "@example/tasks";

const tracing: WebSocketClientMiddleware = {
  async request(call, next) {
    const carrier: Record<string, string> = {};
    propagation.inject(context.active(), carrier);
    for (const key of ["traceparent", "tracestate"]) {
      if (carrier[key] !== undefined) call.metadata[key] = carrier[key];
    }
    await next();
  },
};

const client = createClient({ baseUrl, websocket: { middleware: [tracing] } });
```

You can also pass `metadata` in the options of a single call.

### Baggage

Canon ignores remote baggage by default. Enable it with
`Telemetry().websocket_middleware(propagate_baggage=True)` and add `baggage` to the keys your client
sends. Baggage is untrusted: never use it for authorization or copy it into logs.

[Back to documentation](../../04-websockets.md)
