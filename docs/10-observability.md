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

Use `structlog.contextvars.bind_contextvars()` for request or connection fields.
WebSocket calls share a `connection_id` and get individual `request_id` values.
`slow_ms` applies to HTTP requests and WebSocket calls.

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

`Logging` adds `job_name` and a fresh `job_id` to each pass, item, event
or listener start. Log a business ID to find related retries.

```python
@background.consume(claim_run)
async def execute(run: Run, execute_run: Inject[ExecuteRun]) -> None:
    logger.info("run.started", run_id=run.id)
    await execute_run(run)
```

Use `structlog.contextvars.bind_contextvars(run_id=run.id)` to include it
on later records, including failures.

## Identify a deployment

Set release, environment and constant fields. Choose stderr to reserve stdout.

```python
from fastapi_canon import Composition, Service
from fastapi_canon.logging import Logging

service = Service(name="tasks", version="1.4.2", environment="production")
logs = Logging(stream="stderr", fields={"schema_version": 1})
app = Composition(service=service, logging=logs).build(FastAPI())
```

JSON includes `service`, `service_instance_id` and optional `service_version`
and `environment`. Passing `service="tasks"` alone leaves logging off.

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

Use `logs.activate()` with a name or `Service` outside a composition.

```python
from fastapi_canon.logging import Logging

logs = Logging(exclusive=True)

with logs.activate("market-data"):
    run_worker()
```

The context restores logging on exit. Canon activates logging during app
lifespan and in `composition.container()`.

## Uvicorn

Pass the same settings to Uvicorn to include its messages outside the app lifespan.

```python
import uvicorn
from fastapi_canon.logging import UvicornConfig, uvicorn_config

if __name__ == "__main__":
    config: UvicornConfig = uvicorn_config(logs, service=service)
    uvicorn.run(
        "app.main:app",
        log_config=config,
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

List classes to trace their public async methods. Use `Instrumentation` to mark
additional `expected=` exceptions. Declared errors below 500 already count as
expected. Run `fastapi-canon inspect` to find each feature's `uninstrumented_ports`.

`console()` prints JSON spans. For OTLP, install `opentelemetry-exporter-otlp-proto-http`,
open providers in an SDK factory and
use `service_resource(service)` to match your logs.

```python
from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from fastapi_canon import Service
from fastapi_canon.integrations.opentelemetry import (
    SdkFactory,
    SdkProviders,
    Telemetry,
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

For existing providers, use `Telemetry(sdk=SdkProviders(tracer_provider=tracer))`.
Include `meter_provider=` and `logger_provider=` as needed. Supply `shutdown=`
on `Telemetry` to clean up after the app, `container()`, `run()` or
`run_background()` exits, including failed builds. Factories handle their own cleanup.

- Skip probes with `exclude=lambda scope: scope["path"] == "/health"`.
- Record port durations with `port_metrics=True`.
- Use `Telemetry.disabled()` to keep declarations without recording.

## Trace outbound requests and queries

Install `fastapi-canon[otel-httpx,otel-sqlalchemy]` to trace provided clients
and engines automatically. Set `resources=()` to disable discovery or select
adapters explicitly.

```python
from fastapi_canon.integrations.opentelemetry import ResourceInstrumentation, Telemetry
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

For resources outside your providers, wrap their use in
`with instrument_httpx(client, telemetry), instrument_sqlalchemy(engine, telemetry):`.

## Request logging

```python
app = Composition(features=features, request_logging=True).build(FastAPI())
```

Use `request_logging=True` for HTTP with your own handlers. `Logging` enables
HTTP and WebSocket records on `fastapi_canon.access`. Both report the full
route template, `duration_ms` and `operation`. Sockets and binary streams log
their registered name. Shared connections log `null` and identify each method
on its request record.

| Event | `method` | `outcome` | Additional fields |
| --- | --- | --- | --- |
| `http.request.completed` | HTTP verb | `ok` or `error` (4xx/5xx) | `status`, optional `problem_code` |
| `http.request.aborted` | HTTP verb | `aborted` | `status` if sent |
| `websocket.request`, `websocket.connection` | `WEBSOCKET` | `ok`, `error`, `rejected` or `cancelled` | `connection_id` |

WebSocket tracing is covered in [WebSocket observability](integrations/websockets/09-observability.md).

---

Previous: [9. Database](09-database.md) · [Learning path](README.md) · Next: [11. WebRTC](11-webrtc.md)
