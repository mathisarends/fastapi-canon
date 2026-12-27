# 16. Logging and secrets

Structured JSON logs with request IDs and masked secrets.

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

Records of one request share a `request_id`, returned in `X-Request-ID`. Add fields with
`structlog.contextvars.bind_contextvars(run_id=run.id)`.

```python
from fastapi_canon.integrations import Logging, RequestLogging

logs = Logging(
    format="console",
    level="DEBUG",
    requests=RequestLogging(exclude_success=["/health"], slow_ms=1000),
)
app = Composition(service="tasks", logging=logs).build(FastAPI())
```

| Option on `Logging` | Effect |
| --- | --- |
| `level="DEBUG"` | Level for structlog and Canon. Default `INFO`. |
| `dependencies="WARNING"` | Level for other Python loggers |
| `overrides={"httpx": "INFO"}` | Level for one logger, or `"OFF"` |
| `include_extra=["attempt"]` | Keep these `extra=` fields of Python logs |
| `exclusive=True` | Detach existing handlers |
| `stream="stderr"` | Reserve stdout |

`exclude_success` matches route templates of 2xx responses.

## Identify a deployment

```python
from fastapi_canon import Composition, Service
from fastapi_canon.integrations import Logging

service = Service(name="tasks", version="1.4.2", environment="production")
logs = Logging(stream="stderr", fields={"schema_version": 1})
app = Composition(service=service, logging=logs).build(FastAPI())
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

To log HTTP requests with your own handlers, use `Composition(request_logging=True)`.

## Correlate background jobs

Each job run adds `job_name` and `job_id`. Log a business ID to find retries:

```python
@background.consume(claim_run)
async def execute(run: Run, execute_run: Inject[ExecuteRun]) -> None:
    logger.info("run.started", run_id=run.id)
    await execute_run(run)
```

## Workers and commands

Activate logging outside a composition:

```python
from fastapi_canon.integrations import Logging

logs = Logging(exclusive=True)

with logs.activate("market-data"):
    run_worker()
```

## Uvicorn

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
