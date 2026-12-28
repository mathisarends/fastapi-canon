# 10. Observability

Trace requests, services and queries with OpenTelemetry. For logs, see
[logging](16-logging.md).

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
