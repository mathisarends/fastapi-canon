# 24. Upgrading

Apply the **Breaking changes** of each release in the [changelog](../CHANGELOG.md). Then
check the app and regenerate its clients:

```console
uv add "fastapi-canon~=0.47.0"
fastapi-canon check composition --app app.main:app
fastapi-canon check errors src --fail-on warning --require-complete
fastapi-canon generate --check --diff
fastapi-canon generate
```

Keep old client manifests until the first generation finishes.

## Update an application

[0.47.0](../CHANGELOG.md#0470---2026-12-25) at a glance:

| Before | Now |
| --- | --- |
| `Feature(mcp=, background=)` | `Feature(mcp_mounts=, jobs=)` |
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
