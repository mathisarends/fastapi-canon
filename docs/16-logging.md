# 16. Logging and secrets

JSON on stderr with `schema_version=1`, UTC timestamps and masked secrets.

## Structured logging

```python
import structlog
from fastapi import FastAPI
from fastapi_canon import Composition
from fastapi_canon.integrations import Logging

logger = structlog.get_logger(__name__)
app = Composition(service="tasks", logging=Logging()).build(FastAPI())


@app.get("/tasks")
async def tasks() -> list[str]:
    logger.info("tasks.listed", count=0)
    return []
```

| Scope | Log fields |
| --- | --- |
| HTTP request | `request_id`, returned in `X-Request-ID` |
| WebSocket, including FastAPI routes and middleware | One `connection_id` per connection |
| Canon WebSocket call | The same `connection_id` and a fresh `request_id` |
| Active span | `trace_id` and `span_id` |

## Share configuration across packages

Run the [API](../examples/logging_workspace/api.py) and [worker](../examples/logging_workspace/worker.py)
in separate processes.

```console
uv run --frozen fastapi-canon serve --app examples.logging_workspace.api:app
curl -H "Content-Type: application/json" -d "[100,250]" http://127.0.0.1:8000/total
echo "100 250" | uv run --frozen python -m examples.logging_workspace.worker
```

```python
# observability.py
from fastapi_canon.integrations import Logging, RequestLogging

logs = Logging(
    include_extra=["attempt"],
    overrides={"gateway": "INFO", "gateway.wire": "OFF"},
    requests=RequestLogging(exclude_success=["/health"], slow_ms=1000),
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
| `level="DEBUG"` | Level for structlog and Canon. Default `INFO`. |
| `format="console"` | Compact output without `schema_version` or trailing line breaks in event names |
| `dependencies="WARNING"` | Level for other Python loggers |
| `overrides={"httpx": "INFO"}` | Level for a logger and its children, or `"OFF"` |
| `include_extra=["attempt"]` | Keep these `extra=` fields of Python logs |
| `exclusive=True` | Detach existing handlers |
| `stream="stdout"` | Write logs to stdout |
| `overrides={"fastapi_canon.operations.jobs": "WARNING"}` | Hide `job.completed` and `job.cancelled` across jobs. Keep failures, stream and MCP events. |

```python
from fastapi_canon.integrations import JobLogging, Logging, RequestLogging

logs = Logging(
    requests=RequestLogging(exclude_success=[live, tunnel, "/ops/ready"], slow_ms=500),
    jobs=JobLogging(exclude_success=[poll], slow_ms=2000),
)
```

| Exclusion | Skips |
| --- | --- |
| HTTP handler | Successful responses from the selected API route or worker probe, including router prefixes. |
| WebSocket declaration | Successful connections. Individual calls remain visible. |
| Full route template | Successful requests and connections on that path. |
| Periodic, consumer or listener function | Successful runs of that handler. |
| `slow_ms` | Keep slow requests and jobs. Failures and cancellations always survive exclusions. |
| `RequestLogging(enabled=False)` | Keep IDs without request records. |

## Identify a deployment

```python
from fastapi_canon import Composition, Service
from observability import logs

service = Service(name="tasks", version="1.4.2", environment="production")
app = Composition(service=service, logging=logs).build(FastAPI())
```

Concurrent apps share one `Service` and `Logging` configuration per process.
For in-process tests with distinct services, omit `logging` on both apps.

```python
backend = Composition(service="backend").build(FastAPI())
browser = Composition(service="browser").build(FastAPI())
```

## Protect application events

Install `fastapi-canon[settings]`. Creating a `Settings` instance masks its secrets in every
later log record:

```python
from pydantic import SecretStr
from fastapi_canon.integrations import Settings


class BrokerSettings(Settings, env_prefix="BROKER_"):
    api_key: SecretStr


settings = BrokerSettings()
```

Register the settings of a library that uses Pydantic's own `BaseSettings`:

```python
from fastapi_canon.logging import register_secrets
from vendor_sdk import VendorSettings

vendor = VendorSettings()
register_secrets(vendor)
```

Canon also masks authorization headers, cookies, URL passwords, JWTs and private keys. Secrets
shorter than eight characters are not masked. Add your own rules:

```python
import re
from fastapi_canon.integrations import Logging, Redaction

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

| Event | `outcome` | Fields |
| --- | --- | --- |
| `http.request.completed` | `ok`, `error` | `method`, `status`, `problem_code`, `duration_ms`, `operation` |
| `http.request.aborted` | `aborted` | `method`, `duration_ms`, `operation` |
| `websocket.request`, `websocket.connection` | `ok`, `error`, `rejected`, `cancelled` | `connection_id`, `duration_ms`, `operation` |
| `sse.stream.completed`, `sse.stream.aborted` | `ok`, `error`, `aborted` | `operation`, `duration_ms`, `problem_code` |
| `mcp.tool.completed`, `mcp.prompt.completed`, `mcp.resource.completed` | `ok`, `error`, `cancelled` | `operation`, `duration_ms`, `problem_code` |
| `job.completed`, `job.failed`, `job.cancelled` | `ok`, `error`, `cancelled` | `job_name`, `job_id`, `duration_ms`, plus `exception` on failure |

To log HTTP requests with your own handlers, use `Composition(request_logging=True)`.

## Correlate background jobs

Use `bound_contextvars` to add fields alongside job or request IDs.

```python
from structlog.contextvars import bound_contextvars


@background.consume(claim_run)
async def execute(run: Run, execute_run: Inject[ExecuteRun]) -> None:
    with bound_contextvars(run_id=run.id):
        logger.info("run.started")
        await execute_run(run)
```

## Workers and commands

`log_context` starts with only the supplied fields and restores the caller's fields on exit.

```python
from fastapi_canon.logging import log_context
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
from fastapi_canon.logging import UvicornConfig, uvicorn_config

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

Previous: [15. Authentication](15-authentication.md) · [Docs](README.md) ·
Next: [17. Database migrations](17-database-migrations.md)
