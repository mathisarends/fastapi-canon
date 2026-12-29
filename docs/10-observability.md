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

```python
from fastapi_canon.integrations import OperationSpans, Telemetry

telemetry = Telemetry(operation_spans=OperationSpans(jobs=False))
```

| `operation_spans` | Effect |
| --- | --- |
| `True` (default) or `False` | Enable or disable all three groups together. |
| `OperationSpans(fastapi=False)` | Skip FastAPI operation spans. Keep the HTTP server span and SSE outcome. |
| `OperationSpans(jobs=False)` | Skip background job spans. |
| `OperationSpans(mcp=False)` | Skip Canon MCP spans and leave FastMCP tracing unchanged. |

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
| `Telemetry.disabled()` | Keep declarations without recording, including in standalone workers. |

## Export with OTLP

```console
uv add "fastapi-canon[otel-otlp]"
```

```dotenv
OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318
OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
OTEL_TRACES_EXPORTER=otlp
OTEL_METRICS_EXPORTER=otlp
```

```python
from fastapi_canon.integrations import Telemetry
from fastapi_canon.integrations.opentelemetry import otlp

composition = Composition(service="tasks", telemetry=Telemetry())

# Or set the collector base URL in code.
telemetry = Telemetry(sdk=otlp(endpoint="http://collector:4318"))
```

| Configuration | Export |
| --- | --- |
| No endpoint or exporter | Use existing global providers |
| Base URL | Append `/v1/traces`, `/v1/metrics` and, with `logs=True`, `/v1/logs` |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | Full traces URL. Likewise for metrics and logs. |
| `OTEL_METRICS_EXPORTER=none` | Skip automatic metric export |
| `OTEL_SDK_DISABLED=true` | Skip OTLP setup |
| `sdk=otlp()` | Use HTTP(S) collector URLs from the environment with `http/protobuf`. Put credentials in headers. |
| Explicit `sdk=` | Override automatic selection. A context manager can yield `SdkProviders` and close them on exit. |

Supply `service=` for OTLP. Canon closes its providers when the composition stops.
In a custom `SdkFactory`, pass `service_resource(service)` to your providers.
Set credentials through `OTEL_EXPORTER_OTLP_HEADERS`.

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
