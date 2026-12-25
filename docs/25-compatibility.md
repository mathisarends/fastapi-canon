# 25. Compatibility

[Canon 0.46.0](https://pypi.org/project/fastapi-canon/0.46.0/) supports
Python 3.12–3.15 and generates [Python and TypeScript app SDKs](06-codegen.md).
See the [upgrade guide](24-upgrading.md) and
[verified releases](93-releases.md#current-versions) for earlier versions.

## Package versions

The [base install](24-upgrading.md#transports) includes SSE and WebSockets.
All integrations share the Canon version. Check the installed package in Python.

```python
from fastapi_canon import __version__

print(__version__)
```

Before 1.0, a minor release can contain breaking changes. Bound the requirement
to the minor version you tested, and raise it with the
[upgrade guide](24-upgrading.md):

```console
uv add "fastapi-canon~=0.47.0"
```

| Dependency | Supported range |
| --- | --- |
| Python | 3.12 to 3.15 |
| FastAPI | >=0.165,<1 |
| Dishka | >=1.10,<1.11 |
| Pydantic | >=2.11.2,<3 |
| MCP | FastMCP >=4.2,<5 and Pydantic >=2.12,<3 |

[Package metadata](../pyproject.toml) lists all bounds. The [lockfile](../uv.lock)
pins development versions.

Use `dependencies=[Annotated[User, Depends(current_user)]]`
on FastAPI 0.167 or later. Use `dependencies=[Depends(current_user)]` to
support the full FastAPI range.

## Verification scope

The 0.46.0 release passed Linux checks on Python 3.12–3.15, Windows checks on
3.14 and 3.15, PostgreSQL, minimum and current dependency checks, and all 13
public-index installations.

The [wheel checks](90-contributing.md#verify-release-artifacts) install the
core, individual extras and combined configurations in fresh environments.
Minimum checks resolve the lowest compatible direct dependencies. Transitive
dependencies resolve normally.

- SSE clients run with HTTPX or HTTPX2. The Python app SDK defaults to HTTPX2.
- [WebSocket contract checks](95-websocket-parity.md) cover generated clients. Verify
  mounting, authentication and application dependencies in the consuming app.

## Upstream internals

Canon relies on some upstream behavior that is not documented as public API.

| Upstream | Internal behavior | Used by | Guard |
| --- | --- | --- | --- |
| FastAPI | `app._telemetry` configuration dictionary | `otel` native bridge | Field check before installation; telemetry bridge check |
| FastAPI | `APIRoute.dependant` lists route dependencies before parameter dependencies | Dependency origins in `inspect_app()` | Introspection tests |
| FastAPI | `include_router` appends event handlers to the parent router | Router lifespan composition | Startup and shutdown tests |
| FastAPI | `Dependant` fields and `ModelField` attributes | Composition inspection | Introspection and contract tests |
| FastAPI | `iter_route_contexts` and `RouteContext` | Effective route paths, contract export and selection | Core minimum 0.165.0; 0.143.1 is the first version with WebSocket paths for included routers; route and contract tests |
| FastAPI | `solve_dependencies` and `fastapi_inner_astack` in the connection scope | WebRTC ICE providers and generators after the gates | WebRTC signaling tests |
| FastAPI | `request_params_to_args` | Gate input validation | Gate input tests |
| FastAPI | Mutating `router.routes` before `include_router` | Request-scope installation | Scope tests for direct and included routes |
| FastAPI | `openapi_extra` passed by identity to included routes | Declaration origins and endpoint lookup | Introspection tests through nested includes |
| Dishka | Container registry, provider factories and `__dishka_orig_func__` | Composition checks, injected routes | Range `<1.11` |
| Dishka | `dishka.integrations.base` injection helpers | HTTP and WebSocket injection | Range `<1.11` |

The weekly upstream canary tests newer dependencies within the declared ranges.
Check a specific FastAPI version with
`uv run --frozen python scripts/check_telemetry.py --python 3.12 --fastapi VERSION`.

## Earlier releases

[Release records](93-releases.md#current-versions) link to the original CI runs,
manifests and artifacts, including the standalone transport packages.
[Historical compatibility results](https://github.com/mathisarends/fastapi-canon/blob/e58401ea130e059d42b93e0712e6821b6d8d5adb/docs/25-compatibility.md)
retain the dependency combinations and recovery notes for those releases.
