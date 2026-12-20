# 10. Observability

Use structured logs to find the events for a request. Add tracing to see where
the time went.

## Structured logging

Canon includes structlog. Enable JSON on stdout with one setting:

```python
import structlog
from fastapi import FastAPI
from fastapi_canon import Composition
from fastapi_canon.logging import Logging

logger = structlog.get_logger(__name__)
app = Composition(logging=Logging(service="tasks")).build(FastAPI())


@app.get("/tasks")
async def tasks() -> list[str]:
    logger.info("tasks.listed", count=0)
    return []
```

The application event and the HTTP record share a fresh `request_id`. Clients
receive it in `X-Request-ID`. With tracing, each record also carries the active
`trace_id` and `span_id`.

Canon WebSockets emit `websocket.connection` with a `connection_id` and
`rpc.request` with a fresh `request_id` for each call. Handlers share these
IDs. The access records use route templates and registered method names.
`slow_ms` applies to calls and HTTP requests. It excludes connection lifetimes.

For development, pass the values from your application settings:

```python
from fastapi_canon.logging import Logging, RequestLogging

logging = Logging(
    service="tasks",
    format="console",
    level="DEBUG",
    requests=RequestLogging(exclude_success=["/health"], slow_ms=1000),
)
```

- `level` defaults to `INFO` for structlog and Canon. Other Python loggers
  default to `dependencies="WARNING"`. Use `overrides={"httpx": "INFO"}` to
  enable one logger and its children.
- `exclude_success` matches 2xx route templates. Slow responses and aborted
  requests log at warning level, 5xx responses at error level.
- Logging is process-wide while the app lifespan is active. You can build
  apps with different settings together and run them in separate
  `with TestClient(app):` blocks. Overlapping lifespans must share settings.
  Canon restores the previous configuration when the last lifespan exits.
- Existing handlers still receive records. Canon filters duplicate Uvicorn
  access logs for these requests.

## Tracing

Install `fastapi-canon[otel]` and add `Telemetry` to your composition.

```python
from fastapi_canon.integrations.opentelemetry import Telemetry, console, instrument

tasks = Feature(
    name="tasks",
    routers=[router],
    providers=[TaskProvider],
    integrations=[
        instrument(TaskRepository),
        instrument(TaskService, expected=(TaskNotFound,)),
    ],
)
app = Composition(
    features=[tasks],
    integrations=[Telemetry(sdk=console(service_name="tasks"))],
).build(FastAPI())
```

Every public `async` method of an instrumented port gets a span, nested under
FastAPI's HTTP span. Declared errors below 500 and `expected=` exceptions are not
recorded as failures. `console(...)` prints spans as JSON; for a real exporter,
pass your own SDK factory:

```python
@contextmanager
def otlp() -> Iterator[SdkProviders]:
    provider = TracerProvider(resource=Resource.create({"service.name": "tasks"}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    try:
        yield SdkProviders(tracer_provider=provider)
    finally:
        provider.shutdown()


Telemetry(sdk=otlp)
```

## Useful options

| Option | Use |
| --- | --- |
| `exclude=lambda scope: scope["path"] in {"/health"}` | Skip health checks |
| `port_metrics=True` | Record port durations as metrics |
| `Telemetry.disabled()` | Keep `instrument(...)` declarations, record nothing |

HTTPX clients and SQLAlchemy engines from your providers are instrumented
automatically with `fastapi-canon[otel-httpx]` or `[otel-sqlalchemy]`.

## Request logging

```python
app = Composition(features=features, request_logging=True).build(FastAPI())
```

Use `request_logging=True` alone to keep your own handlers and levels.
`Logging` already enables these records. The `fastapi_canon.access` logger
emits one `http.request.completed` or `http.request.aborted` event:

```json
{"method": "POST", "route": "/tasks/{task_id}", "status": 404, "duration_ms": 8.4, "problem_code": "task_not_found"}
```

Access records use route templates and omit raw URLs, headers and bodies.
Choose safe fields for your own events and check dependency logs before
enabling debug output.

WebSocket tracing is covered in [WebSocket observability](integrations/websockets/09-observability.md).

---

Previous: [9. Database](09-database.md) · [Learning path](README.md) · Next: [11. WebRTC](11-webrtc.md)
