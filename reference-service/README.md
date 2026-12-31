# Reference service

The [tasks API](src/app/main.py) uses SQLite and bearer tokens. Run from the repository root.

```console
uv sync --frozen --all-groups
cd reference-service
uv run --frozen --project .. fastapi-canon check structure --require-complete
uv run --frozen --project .. python -m pytest -q
uv run --frozen --project .. alembic upgrade head
uv run --frozen --project .. uvicorn app.main:app --reload
```

```console
curl -H "Authorization: Bearer local-development-token" http://localhost:8000/api/v1/tasks
```

## Trace a request

From the repository root, start the collector and run each server in a separate terminal.

```console
docker compose -f reference-service/compose.telemetry.yml up -d
uv run --frozen --directory reference-service --project .. alembic upgrade head
```

Start these commands in two terminals:

```console
uv run --frozen --directory reference-service --project .. uvicorn app.telemetry_demo:create_tasks_app --factory --port 8000 --no-access-log
uv run --frozen --directory reference-service --project .. uvicorn app.telemetry_demo:create_notifier_app --factory --port 8001 --no-access-log
```

Send one request (PowerShell users can use `curl.exe`):

```console
curl -X POST http://localhost:8000/api/v1/demo/notify
```

Open [Grafana](http://localhost:3000), select Explore and query Loki for
`{service_name="notifier"} |= "Notification received"`. Follow the trace ID to Tempo.

```console
docker compose -f reference-service/compose.telemetry.yml down
```
