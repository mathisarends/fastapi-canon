# 10. Observability

Trace requests, services and queries with OpenTelemetry. For logs, see
[logging](16-logging.md).

## Automatic spans

```python
from fastapi_canon.integrations import Logging, Telemetry
from fastapi_canon.integrations.opentelemetry import console

app = Composition(
    service="projects",
    features=[projects],
    background=[jobs],
    logging=Logging(),
    telemetry=Telemetry(sdk=console()),
).build(FastAPI())
```

| Boundary | Span |
| --- | --- |
| HTTP | FastAPI server span with route template, dependencies, endpoint and serialization |
| SSE | Same server span through the last frame. Read `canon.stream.outcome` for success, failure or disconnect. |
| WebSocket | Separate method and stream spans. [Connection spans](websockets/09-observability.md) are optional. |
| MCP | Tool, prompt or resource operation under its request. Server spans use templates. Configure FastMCP client spans separately. |
| Background | One root per listener attempt, periodic pass or claimed item, including cleanup. Empty polls are skipped. |
| SQLAlchemy | Child span per statement with [engine instrumentation](#trace-outbound-requests-and-queries) |

Jobs and MCP report `canon.operation.outcome` as `ok`, `error` or `cancelled`.
Join logs on `trace_id` and `span_id`.

## Tracing

Install `fastapi-canon[otel]`.

```python
from fastapi_canon.integrations import Instrumentation, Telemetry
from fastapi_canon.integrations.opentelemetry import console

tasks = Feature(
    name="tasks",
    routers=[router],
    providers=[TaskProvider],
    instrumentation=[
        TaskRepository,
        Instrumentation(TaskService, expected=[CacheMiss]),
    ],
)
app = Composition(
    service="tasks",
    features=[tasks],
    telemetry=Telemetry(sdk=console()),
).build(FastAPI())
```

- Listed classes get a span per public async method.
- Mark expected exceptions with `expected=`. Declared errors below 500 already count.
- `fastapi-canon inspect` lists `uninstrumented_ports`.

| Option on `Telemetry` | Effect |
| --- | --- |
| `sdk=console()` | Print spans as JSON |
| `sdk=SdkProviders(tracer_provider=tracer)` | Use existing providers |
| `exclude=lambda scope: scope["path"] == "/health"` | Skip probes |
| `port_metrics=True` | Record port durations |
| `logs=True` | Enable native OpenTelemetry logs independently of Canon JSON logging |
| `shutdown=` | Clean up providers you pass in |
| `Telemetry.disabled()` | Keep declarations without recording |

## Export with OTLP

Install `opentelemetry-exporter-otlp-proto-http`.

```python
from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from fastapi_canon import Service
from fastapi_canon.integrations import Telemetry
from fastapi_canon.integrations.opentelemetry import (
    SdkFactory,
    SdkProviders,
    service_resource,
)


@contextmanager
def otlp(service: Service) -> Iterator[SdkProviders]:
    provider = TracerProvider(resource=service_resource(service))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    try:
        yield SdkProviders(tracer_provider=provider)
    finally:
        provider.shutdown()


sdk: SdkFactory = otlp
Telemetry(sdk=sdk)
```

## Trace outbound requests and queries

With `fastapi-canon[otel-httpx,otel-sqlalchemy]`, Canon traces provided clients and engines
automatically. Choose adapters yourself, or pass `resources=()` to turn it off:

```python
from fastapi_canon.integrations import Telemetry
from fastapi_canon.integrations.opentelemetry import ResourceInstrumentation
from fastapi_canon.integrations.opentelemetry.httpx import (
    HttpxClients,
    instrument_httpx,
)
from fastapi_canon.integrations.opentelemetry.sqlalchemy import (
    SqlAlchemyEngines,
    instrument_sqlalchemy,
)

adapters: list[ResourceInstrumentation] = [
    HttpxClients(),
    SqlAlchemyEngines(pool_name="jobs"),
]
telemetry = Telemetry(resources=adapters)
```

Trace a resource outside your providers:

```python
with instrument_httpx(client, telemetry), instrument_sqlalchemy(engine, telemetry):
    ...
```

See [WebSocket observability](websockets/09-observability.md) for spans and metrics of
WebSocket calls.

---

Previous: [9. Database](09-database.md) · [Docs](README.md) · Next: [11. WebRTC](11-webrtc.md)
