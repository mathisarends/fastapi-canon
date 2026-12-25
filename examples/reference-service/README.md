# Reference service

A small task API demonstrating feature slices, repositories, mapping, transactions,
and authentication with the real `fastapi-canon` library. Features contribute
providers, `Router` declarations, and typed error catalogs. `Composition`
owns the Dishka container and its shutdown; the application has no local Feature
implementation or second container/lifespan manager.

The [tasks feature](src/app/features/tasks/feature.py) declares `tables=[TaskModel]`.
Canon's [Database](../../docs/09-database.md) provides the request transaction
and checks the Alembic revision at startup.

Settings come from environment variables, `.env` or the committed
[local.env](local.env), which selects SQLite and the local bearer token. If you
previously ran `app.schema`, keep the old file and set `DATABASE_URL` to a fresh
SQLite path for this demo.

From the repository root, install the shared environment, then run the example
from its own directory while explicitly selecting the root project:

```console
uv sync --frozen --all-groups
cd examples/reference-service
uv run --frozen --project ../.. fastapi-canon check composition --composition app.main:composition
uv run --frozen --project ../.. fastapi-canon db tables
uv run --frozen --project ../.. fastapi-canon db upgrade head
uv run --frozen --project ../.. uvicorn app.main:app --reload
```

The task API is available under `/api/v1/tasks` with interactive documentation at
`/docs`. Task routes require `Authorization: Bearer local-development-token`.
Use a production `TokenVerifier` and your own credentials outside the local demo.

## Act as the signed-in user

The [task router](src/app/features/tasks/presentation/router.py) requires
[`signed_in`](src/app/authentication/presentation/gates.py). Dishka passes the
verified [`CurrentUser`](src/app/application/current_user.py) to a new
[`TaskService`](src/app/features/tasks/application/service.py) per request.

```python
async def complete(task_id: UUID, tasks: Inject[TaskService]) -> TaskResponse:
    task = await tasks.complete(task_id=task_id)
    return to_response(task)
```

The application owns `CurrentUser`. The domain stores only the owner's ID.
Each user sees only their own tasks. Completing someone else's task returns
the same `404 task_not_found` as a missing task.

## HTTP contract

The task router inherits the 401 mapping from `signed_in`. Only `complete`
declares `task_not_found`. Check the declarations and HTTP responses from the
repository root.

```console
uv run --frozen fastapi-canon check errors examples/reference-service/src --fail-on warning --require-complete
uv run --frozen --directory examples/reference-service --project ../.. python -m pytest -q
```

Errors use Canon's RFC 9457 `application/problem+json` contracts with the codes
`authentication_required`, `task_not_found` and `validation_error`.
401 responses keep `WWW-Authenticate: Bearer`.

Router `namespace=` values name the operations `tasks.create`,
`tasks.list_recent`, `tasks.complete` and `system.health`, so generated SDKs
group them as `client.tasks.create(...)`.

## Test the task API

[The application module](src/app/main.py) exports `app` for Uvicorn and
`composition` for [tests](../../docs/14-testing.md) and workers. Use a test
database to exercise the task routes and public `/health` endpoint.

```python
from fastapi_canon.integrations.database import Database

from app.main import composition, create_app

selected = composition.for_test(features=["tasks"], database=Database.for_test())
test_app = create_app(selected)
```

## Local telemetry demo

The normal application has no exporter. Its tasks feature declares
`TaskRepository` and `TaskService` in `instrumentation=`. The application uses
`Telemetry.disabled()` by default, so Composition adds the Dishka decorators
only when telemetry records.

When constructing `TaskService` outside a request, pass a `CurrentUser`
explicitly. To capture traces with application-owned providers, pass
[`telemetry=Telemetry(...)`](../../docs/10-observability.md) to
`composition.for_test(...)`.

For the opt-in demo, run from the repository root:

```console
uv sync --frozen --all-groups
docker compose -f examples/reference-service/compose.telemetry.yml up -d
uv run --frozen --directory examples/reference-service --project ../.. fastapi-canon db upgrade head
```

Start these commands in two terminals:

```console
uv run --frozen --directory examples/reference-service --project ../.. uvicorn app.telemetry_demo:create_tasks_app --factory --port 8000 --no-access-log
uv run --frozen --directory examples/reference-service --project ../.. uvicorn app.telemetry_demo:create_notifier_app --factory --port 8001 --no-access-log
```

Send one request (PowerShell users can use `curl.exe`):

```console
curl -X POST http://localhost:8000/api/v1/demo/notify
```

This returns `{"status":"sent"}` and produces a trace containing both HTTP server
spans, a NotificationGateway port span and an outgoing HTTPX2 span. `tasks`
logs `Sending notification` and `notifier` logs `Notification received` with
`logging.getLogger(__name__).info(...)`.

Both applications use `Composition(features=features, request_logging=True)`,
which adds `http.request.completed` records with request fields and server-span
IDs. `--no-access-log` disables Uvicorn's access lines.

Logs take one path: Python logging -> the application-owned OTel
`LoggingHandler` -> OTLP/HTTP -> the LGTM collector -> Loki. Traces use OTLP/HTTP
through the same collector to Tempo.

The demo installs the Python handler once at startup and routes `uvicorn.error`
through it. `Telemetry(logs=False)` disables native FastAPI exception log
events, so a propagated exception has one Uvicorn traceback. Canon never
configures process-wide logging.

To find the correlated records:

1. Open [Grafana](http://localhost:3000) and select **Explore -> Loki**. Wait a
   few seconds for the batch exporters, then run
   `{service_name="notifier"} |= "Notification received"` (last 15 minutes).
2. Expand that line and select **View trace** on its `trace_id` field. This opens
   the distributed trace in Tempo, including the `tasks` and `notifier` spans.
3. On a span, select **Logs for this span**. The provisioned query is
   `{service_name=~"tasks|notifier"} | trace_id = "<trace-id>"`. It deliberately
   filters by trace across both services, so the results contain the two service
   messages and both completion records for exactly this request.
4. Expand either completion record to inspect `method`, `route`, `status`,
   `duration_ms`, `trace_id` and `span_id`. Normal task routes also show
   `problem_code` when a Canon problem is returned, plus repository/SQL spans.

The mounted [Grafana provisioning](grafana-datasources.yml) configures both
Loki derived fields and Tempo `tracesToLogsV2`; the two-second time margin includes
completion records around the span boundary. It follows
[Grafana's correlation configuration](https://grafana.com/docs/grafana/latest/datasources/tempo/configure-tempo-data-source/configure-trace-to-logs/).
The collector is local development infrastructure using
[Grafana's LGTM image](https://github.com/grafana/docker-otel-lgtm).

Each service owns its SDK provider and shuts it down after Dishka closes
engines and clients. The demo exports traces and Python logs, samples
parent-based at ratio 1.0 and never sets global providers. `/health` is excluded
from tracing but still logged.

Override `NOTIFIER_URL`, `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` or
`OTEL_EXPORTER_OTLP_LOGS_ENDPOINT` for other local ports. Infrastructure
providers receive the application's `Telemetry` from Dishka. Canon's adapters
instrument only the owned HTTPX2 client and SQLAlchemy engine.

Stop the collector with:

```console
docker compose -f examples/reference-service/compose.telemetry.yml down
```
