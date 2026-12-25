# 10. Observability

## Structured logging

Set the service name and enable JSON on stdout.

```python
import structlog
from fastapi import FastAPI
from fastapi_canon import Composition
from fastapi_canon.logging import Logging

logger = structlog.get_logger(__name__)
app = Composition(service="tasks", logging=Logging()).build(FastAPI())


@app.get("/tasks")
async def tasks() -> list[str]:
    logger.info("tasks.listed", count=0)
    return []
```

Application and HTTP records share a `request_id`, returned in `X-Request-ID`.
Tracing adds `trace_id` and `span_id`.

Each request and WebSocket connection starts with an empty structlog context.
Fields bound with `structlog.contextvars.bind_contextvars()` last for that scope.

Canon WebSockets emit `websocket.connection` with a `connection_id` and
`websocket.request` with a fresh `request_id` for each call. Handlers share these
IDs. The access records use registered method names and the full route template,
including the `Composition` prefix.
`slow_ms` applies to calls and HTTP requests. It excludes connection lifetimes.

For development, switch to console output and set a slow request threshold.

```python
from fastapi_canon.logging import Logging, RequestLogging

logs = Logging(
    format="console",
    level="DEBUG",
    requests=RequestLogging(exclude_success=["/health"], slow_ms=1000),
)
app = Composition(service="tasks", logging=logs).build(FastAPI())
```

- `level` defaults to `INFO` for structlog and Canon. Other Python loggers
  default to `dependencies="WARNING"`. Use `overrides={"httpx": "INFO"}` to
  enable one logger and its children, or `"OFF"` to silence them.
- `exclude_success` matches 2xx route templates, or the request path when a
  response has no template, such as a mounted probe. `check composition --app`
  warns about an entry that matches no route. Slow responses and aborted requests log
  at warning level, 5xx responses at error level.
- Overlapping lifespans must share the same service and logging settings.
  Canon restores process-wide logging when the last lifespan exits.
- Existing handlers still receive records unless you set
  [`exclusive=True`](#protect-application-events). Canon filters duplicate
  Uvicorn access logs for these requests.

## Correlate background jobs

With `Logging`, every periodic pass, claimed item, event and listener start gets a
fresh context with `job_name` and `job_id`. Log a business ID once to find all jobs
that handled it, including retries.

```python
@background.consume(claim_run)
async def execute(run: Run, execute_run: Inject[ExecuteRun]) -> None:
    logger.info("run.started", run_id=run.id)
    await execute_run(run)
```

To put the ID on every later record of the job, including Canon's failure record,
call `structlog.contextvars.bind_contextvars(run_id=run.id)` in the handler instead.

## Identify a deployment

Pass a `Service` to include the release and environment on every JSON record.
Use `fields` for constant string, numeric or boolean values. Choose stderr to
leave stdout free for command output.

```python
from fastapi_canon import Composition, Service
from fastapi_canon.logging import Logging

service = Service(name="tasks", version="1.4.2", environment="production")
logs = Logging(stream="stderr", fields={"schema_version": 1})
app = Composition(service=service, logging=logs).build(FastAPI())
```

JSON records include `service`, a process-specific `service_instance_id` and,
when supplied, `service_version` and `environment`. The string shorthand
`service="tasks"` means `Service(name="tasks")`. A service alone leaves logging off.

## Protect application events

Install `fastapi-canon[settings]`. Inherit from `Settings` and mark credentials
with `SecretStr` or `SecretBytes`.

```python
from pydantic import SecretStr
from fastapi_canon.integrations.settings import Settings


class BrokerSettings(Settings, env_prefix="BROKER_"):
    api_key: SecretStr


settings = BrokerSettings()
```

Set `BROKER_API_KEY` in each worker. Loading settings registers wrapped secrets,
including nested values, with running and future Canon loggers. JSON and console
output mask them in formatted exceptions too. `Settings` hides inputs in
validation error messages by default.

Registration lasts for the process lifetime, including rotated values. It skips
values shorter than eight characters or bytes after trimming. Keep short
secrets and per-request data out of logs.

- For existing Pydantic models or individual wrapped credentials, call
  `register_secrets(value)` from `fastapi_canon.logging`.
- For fixed values use `Redaction(secrets=[settings.api_key])`. This skips `None`
  and rejects short secrets. Matching covers JSON, URL, HTML and `repr` escaping.
- Already tracking secrets? Pass `Redaction(secret_source=loaded_secrets)`.
  Return a cached `frozenset` of `SecretStr` or `SecretBytes` values per event.
  If lookup fails or returns invalid or short secrets, Canon replaces the
  entire event with `[REDACTED]`.
- By default Canon masks credential fields, authorization and cookie headers,
  URL passwords, sensitive query parameters, assignments, JWTs and private keys.
  Counts like `max_tokens` and cursors like `page_token` stay readable.
  Pydantic and dataclass fields with `repr=False` stay hidden.

Add rules for your provider and select which Python `logging` extras to keep.

```python
import re
from fastapi_canon.logging import Logging, Redaction

logs = Logging(
    include_extra=["attempt"],
    redaction=Redaction(
        keys=["x-provider-secret"],
        query_params=["code"],
        patterns=[re.compile(r"\bprov_live_[A-Za-z0-9]+\b")],
    ),
)
```

Keys mask whole values regardless of case, hyphens or underscores.
Use trusted patterns only. Each runs on every string.
In your own structlog pipeline, put `logs.redaction.processor()` after
`format_exc_info` and before rendering.

Use `Logging(exclusive=True)` to detach existing handlers until exit.
Trace exporters and later handlers stay unfiltered. Keep bodies, prompts and
private data out of logs.

## Workers and commands

Call `logs.activate()` with a service name or `Service` to log from a standalone
worker or command.

```python
from fastapi_canon.logging import Logging

logs = Logging(exclusive=True)

with logs.activate("market-data"):
    run_worker()
```

The context restores the previous settings even if the worker raises. A composition
activates logging in its app lifespan and in `composition.container()`.

## Uvicorn

Pass the same settings to Uvicorn to include its messages outside the app lifespan.

```python
import uvicorn
from fastapi_canon.logging import uvicorn_config

if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        log_config=uvicorn_config(logs, service=service),
        access_log=False,
    )
```

Use this with Canon request logging. It replaces Uvicorn's raw HTTP access
lines and removes the request target from Uvicorn's WebSocket handshake
messages.

### Startup failures

Under `uvicorn app.main:app`, Canon's logging ends with the app lifespan. Uvicorn
then prints a failed startup unmasked, including a database password. In
production, run `python -m app.main` as above.

## Tracing

Install `fastapi-canon[otel]` and add `Telemetry` to your composition.

```python
from fastapi_canon.integrations.opentelemetry import Instrumentation, Telemetry, console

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

List a class to instrument it. Wrap it in `Instrumentation` to set options.
Every public `async` method of an instrumented port gets a span, nested under
FastAPI's HTTP span. Declared errors below 500 and `expected=` exceptions are not
recorded as failures.

**List a class in `expected=` only when it is not a declared `Error` below 500.**

`fastapi-canon inspect` and `inspect_app(app)` list each feature's
`uninstrumented_ports`: classes with `async` methods that it provides without
instrumentation. The value is `None` when the composition has no `telemetry=`.
Classes from installed libraries are left out.

`console()` prints spans as JSON using the composition's service identity.
A custom SDK factory may take the `Service`. `service_resource(service)` gives
its spans the identity of your logs.

```python
@contextmanager
def otlp(service: Service) -> Iterator[SdkProviders]:
    provider = TracerProvider(resource=service_resource(service))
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
| `Telemetry.disabled()` | Keep declarations and record nothing |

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
