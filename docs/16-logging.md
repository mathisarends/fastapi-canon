# 16. Logging and secrets

JSON on stderr with `schema_version=1`, UTC timestamps and masked secrets.

## Structured logging

```console
uv add "fastapi-canon[logging]"
```

```python
import structlog
from fastapi_canon import Application
from fastapi_canon.integrations.logging import Logging

logger = structlog.get_logger(__name__)
app = Application(name="tasks", integrations=[Logging()]).build()


@app.get("/tasks")
async def tasks() -> list[str]:
    logger.info("tasks.listed", count=0)
    return []
```

| Scope | Log fields |
| --- | --- |
| HTTP request | `request_id`, returned in `X-Request-ID` |
| WebSocket, including FastAPI routes and middleware | One `connection_id` per connection |
| Canon WebSocket call | Shared `connection_id`, fresh `request_id` |
| Active span | `trace_id` and `span_id` |

## Share configuration across packages

```python
# observability.py
from fastapi_canon.integrations.logging import Logging

logs = Logging(
    include_extra=["attempt"],
    overrides={"gateway": "INFO", "gateway.wire": "OFF"},
)
```

```python
# gateway/client.py
import logging

logger = logging.getLogger(__name__)


def connected(attempt: int) -> None:
    logger.info("gateway.connected", extra={"attempt": attempt})
```

| Option on `Logging` | Effect |
| --- | --- |
| `level="DEBUG"` | Minimum for structlog and Canon. Default `INFO`. |
| `level=ref(AppSettings).log_level` | Read `level`, `dependencies`, `format` or `stream` from [settings](05-composition.md#fail-fast-on-settings) |
| `format="console"` | Compact output without `schema_version`. Trim event names. |
| `dependencies="WARNING"` | Minimum for other loggers |
| `overrides={"httpx": "INFO"}` | Minimum for a logger and descendants, or `"OFF"` |
| `include_extra=["attempt"]` | Keep selected Python `extra=` fields |
| `exclusive=True` | Detach existing handlers |
| `stream="stdout"` | Write logs to stdout |
| `overrides={"fastapi_canon.operations.jobs": "DEBUG"}` | Include debug-level job records |

## HTTP and job levels

```python
from fastapi_canon.integrations.logging import JobLogging, Logging, RequestLogging

logs = Logging(
    requests=RequestLogging(
        exclude_success=[live, tunnel, "/ops/ready"],
        slow_ms=1000,
        completed="INFO",
        client_error="WARNING",
        server_error="ERROR",
        slow="WARNING",
        aborted="WARNING",
    ),
    jobs=JobLogging(
        exclude_success=[poll],
        slow_ms=5000,
        completed="DEBUG",
        failed="ERROR",
        cancelled="INFO",
        slow="WARNING",
    ),
)
```

See [request logging](#request-logging) for HTTP defaults.
Set `server_error="INFO"` if you alert on `status >= 500` instead of log level.

Logger thresholds still apply. The example hides successful `DEBUG` jobs at the default `INFO` threshold.

| Option | Effect |
| --- | --- |
| Excluded HTTP handler | Skip fast 2xx responses, including worker probes. Keep redirects. |
| Excluded WebSocket | Skip successful connections. Keep calls. |
| Excluded route template | Skip fast 2xx responses and successful connections. |
| Excluded job | Skip fast successes. |
| `slow_ms` | Slow requests and jobs bypass exclusions. |
| `RequestLogging(enabled=False)` | Keep IDs without request records. |

## Identify a deployment

```python
from fastapi_canon import Application, Service, Worker
from observability import logs

app = Application(
    name="tasks",
    version="1.4.2",
    environment="production",
    integrations=[logs],
).build()
worker = Worker(
    Service(name="tasks-worker", version="1.4.2", environment="production"),
    background=[jobs],
    integrations=[logs],
)
```

Concurrent apps in one process need the same name, version, environment and `Logging`.
Omit `Logging` when testing distinct services together.

## Protect application events

With `fastapi-canon[settings]`, creating `Settings` masks its secrets in subsequent logs.

```python
from pydantic import SecretStr
from pydantic_settings import SettingsConfigDict
from fastapi_canon.integrations.settings import Settings


class BrokerSettings(Settings):
    model_config = SettingsConfigDict(env_prefix="BROKER_")

    api_key: SecretStr


settings = BrokerSettings()
```

Register third-party Pydantic settings explicitly.

```python
from fastapi_canon.integrations.logging import register_secrets
from vendor_sdk import VendorSettings

vendor = VendorSettings()
register_secrets(vendor)
```

Canon masks authorization headers, cookies, URL passwords, JWTs and private keys.
Registered secrets need at least eight characters.

```python
import re
from fastapi_canon.integrations.logging import Logging, Redaction

logs = Logging(
    include_extra=["attempt"],
    redaction=Redaction(
        keys=["x-provider-secret"],
        query_params=["code"],
        patterns=[re.compile(r"\bprov_live_[A-Za-z0-9]+\b")],
    ),
)
```

| Secret | Mask it with |
| --- | --- |
| An existing Pydantic model or `SecretStr` | `register_secrets(value)` |
| A fixed value | `Redaction(secrets=[settings.api_key])` |
| Values you track yourself | `Redaction(secret_source=loaded_secrets)` |

Trace exporters stay unfiltered. In your own structlog pipeline, put
`logs.redaction.processor()` after `format_exc_info`.

## Request logging

| HTTP request | Default access level |
| --- | --- |
| Completed 2xx, 3xx or 4xx | `INFO` |
| Completed 5xx, including failed readiness probes | `ERROR` |
| Slow | `WARNING`. Slow 4xx and 5xx responses use the higher of the status and slow levels. |
| Aborted | `WARNING`. Always uses `aborted`. |

If Canon or the server logs the exception, the 5xx access record stays at
`WARNING` or below. Uvicorn logs unhandled exceptions at `ERROR`.

| Event | `outcome` | Fields |
| --- | --- | --- |
| `http.request.completed` | `ok`, `error` | `method`, `status`, `problem_code`, `duration_ms`, `operation` |
| `http.request.aborted` | `aborted` | `method`, `duration_ms`, `operation` |
| `websocket.request`, `websocket.connection` | `ok`, `error`, `rejected`, `cancelled` | `connection_id`, `duration_ms`, `operation` |
| `sse.stream.completed`, `sse.stream.aborted` | `ok`, `error`, `aborted` | `operation`, `duration_ms`, `problem_code` |
| `mcp.tool.completed`, `mcp.prompt.completed`, `mcp.resource.completed` | `ok`, `error`, `cancelled` | `operation`, `duration_ms`, `problem_code` |
| `job.completed`, `job.failed`, `job.cancelled` | `ok`, `error`, `cancelled` | `job_name`, `job_id`, `duration_ms`, plus `exception` on failure |

Use existing Python log handlers for HTTP access logs without extras.

```python
from fastapi_canon.integrations.logging import AccessLog

app = Application(integrations=[AccessLog()]).build()
```

## Correlate background jobs

Jobs default to `INFO` on success or cancellation, `WARNING` on slow success and `ERROR` on failure.
Use `bound_contextvars` alongside job or request IDs.

```python
from structlog.contextvars import bound_contextvars


@background.consume(claim_run)
async def execute(run: Run, execute_run: Inject[ExecuteRun]) -> None:
    with bound_contextvars(run_id=run.id):
        logger.info("run.started")
        await execute_run(run)
```

## Workers and commands

`log_context` replaces fields temporarily.

```python
from fastapi_canon.integrations.logging import log_context
from observability import logs

with logs.activate("market-data"):
    for delivery in deliveries:
        with log_context(run_id=delivery.id):
            process(delivery)
```

## Uvicorn

| Lifecycle events | Server logger | Worker without routes |
| --- | --- | --- |
| `service.started`, `service.stopped` | `uvicorn.error` at `INFO` | `fastapi_canon.cli.worker` at `INFO` |
| `service.startup_failed`, `service.shutdown_failed` | `uvicorn.error` at `ERROR` | `fastapi_canon.cli.worker` at `ERROR` |

`overrides={"uvicorn": "WARNING"}` hides successful starts and stops unless
you override `uvicorn.error` separately.

```python
import uvicorn
from fastapi_canon.integrations.logging import UvicornConfig, uvicorn_config

if __name__ == "__main__":
    config: UvicornConfig = uvicorn_config(logs, service=service)
    uvicorn.run(
        "app.main:app",
        log_config=config,
        access_log=False,
    )
```

Run it with `python -m app.main`. Under `uvicorn app.main:app`, a failed startup prints
unmasked. `fastapi-canon serve --app app.main:app` applies this configuration for you.

---

Previous: [15. Authentication](15-authentication.md) · [Docs](README.md) · Next: [20. Routers](20-routers.md)
