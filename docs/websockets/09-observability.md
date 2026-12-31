# WebSocket middleware and OpenTelemetry

## Enable OpenTelemetry

[Add `Telemetry`](../10-observability.md) to `Application` to trace all WebSockets. Configure one
connection with `middleware=`:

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

## Configure signals and providers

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

Payloads, header values, path values and query strings are never recorded.

## Metrics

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

## Write middleware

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

- `scope.outcome` is set after `yield`.
- `connection_opened`, `notification_sent`, `stream_frame_sent`, `stream_frame_received` and `slow_consumer_closed`
  report live activity.
- The first middleware is the outermost. Errors in it are logged and do not affect the call.

## Per-request trace context

Clients continue a trace with a `meta` object next to `params`:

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

Allowed keys are `traceparent`, `tracestate` and `baggage`, up to 4096 bytes in total.

### Python client recipe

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

### TypeScript client recipe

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

### Baggage

Canon ignores remote baggage by default. Enable it with
`Telemetry().websocket_middleware(propagate_baggage=True)`. Never use it for authorization.

[Back to documentation](../04-websockets.md)
