# 24. Upgrading

Apply the **Breaking changes** of each release in the [changelog](../CHANGELOG.md). Then
check the app and regenerate its clients:

```console
uv add "fastapi-canon~=0.54.0"
fastapi-canon check composition --app app.main:app
fastapi-canon check errors src --fail-on warning --require-complete
fastapi-canon generate --check --diff
fastapi-canon generate
```

Keep old client manifests until the first generation finishes.

## Update an application

| Before | Now |
| --- | --- |
| `@router.get(path, response_class=EventSourceResponse)` | [`@router.sse.get(path)`](03-streaming.md#a-typed-event-stream) or `@router.sse.post(path)` for POST |
| `@router.mcp.tool(annotations={"readOnlyHint": True})` | [`annotations=ToolAnnotations(read_only_hint=True)`](12-mcp.md#tool-hints) |
| Job alerts on `fastapi_canon.operations` | [`fastapi_canon.operations.jobs`](16-logging.md#correlate-background-jobs) |
| Credentials in an OTLP URL | [`OTEL_EXPORTER_OTLP_HEADERS`](10-observability.md#export-with-otlp) |
| `requires=[open_session, signed_in]` when `open_session` requires `signed_in` | [`requires=open_session`](15-authentication.md#sign-in-and-check-access) |
| `Logging()` for stdout | [`Logging(stream="stdout")`](16-logging.md#structured-logging) |
| `Inject[ServiceScope[T]]`, `async with services()` | [`Inject[Scoped[T]]`, `async with services.open()`](09-database.md#short-scopes-for-workers-and-streams) |
| `fastapi-canon db upgrade head` | [`alembic upgrade head`](17-database-migrations.md) |
| `@router.webrtc(path, video="sendonly")` | [`@router.webrtc(path, video=Send())`](11-webrtc.md#send-from-typescript) |
| `Feature(checks=[...])` | [Test `inspect_app(app)`](23-checks-and-diagnostics.md#test-which-operations-are-public) |
| `Feature(jobs=[group])` | `Composition(background=[group])` or `Worker(name, background=[group])` |
| `composition.worker(name, jobs=[group]).build(FastAPI())` | [`Worker(name, background=[group])`](13-background.md#declare-workers), then `composition.worker(name)` |
| `build(app, jobs=False)` | `build(app, background=False)` |
| `build(app, jobs=[group])` | `Composition(background=[group])` |
| `@background.task()` | `@background.listener()` |
| `name="List tasks"` | `summary="List tasks"` |
| `openapi_extra={"x-canon-idempotent": True}` | `idempotent=True` |
| `api.tasks.get({ taskId: 42 })` | `api.tasks.get({ taskId: TaskId.parse(42) })` for [typed IDs](26-typescript-client.md#typed-ids) |
| `onCredentialsExpired: () => api.auth.refresh()` | `onCredentialsExpired: ({ client, signal }) => client.auth.refresh({ signal })` |
| `settings.retries is None` | `"retries" not in settings.model_fields_set` for an omitted field |

### Earlier migrations

[Router and feature changes](../CHANGELOG.md#0470---2026-12-25)

| Before | Now |
| --- | --- |
| `Feature(mcp=, background=)` | `Feature(mcp_mounts=)`, `Composition(background=)` |
| `Feature(errors=[...])` | Remove it when the routes [declare their errors](02-errors.md) with `raises=`. |
| `Feature(errors=[...])` for errors every HTTP operation can return | `Feature(raises=[...])` |
| `@webrtc(path)`, `Feature(webrtc=[video])` | `@router.webrtc(path)`, `Feature(routers=[router])` |
| `@tasks.ws.method`, `@router.mcp.tool` | `@tasks.ws.method()`, `@router.mcp.tool()` |
| `router.mcp.tool("read")(f)` | `router.mcp.tool(name="read")(f)` |
| Router and WebSocket options dictionaries | Pass keywords directly or define a local `TypedDict`. |
| `router.include_routers(a, b, tags=tags)` | `Router(include=[a, b], tags=tags)` |
| `@authenticated(error=...)` | `@authenticated(denied=...)` |
| `WebSocket(path, connection="dedicated")` | `WebSocket(path, session=True)` |
| `@router.mcp.tool(auth=...)` | `@router.mcp.tool(requires=...)` |
| `Mcp(cache_ttl=60)` | `Mcp(cache_ttl_seconds=60)` |
| `ErrorRegistry(errors=[...])` | `Feature(raises=[...])` |
| `activate_logging(logs, service=name)` | `logs.activate(name)` |
| `Telemetry(tracer_provider=t)` | `Telemetry(sdk=SdkProviders(tracer_provider=t))` |
| `generator = "sse"` | `transports = ["sse"]` |
| `check errors src --strict` | `check errors src --fail-on warning` |

## Older versions

From 0.45 or earlier, first follow the
[0.46 upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.46.0/docs/24-upgrading.md).
Look up a migration code offline:

```console
fastapi-canon explain CANON-029-NATIVE-SSE-ROUTES
```
