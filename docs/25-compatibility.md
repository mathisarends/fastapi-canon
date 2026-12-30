# 25. Compatibility

| Dependency | Supported range |
| --- | --- |
| Python | 3.12 to 3.15 |
| FastAPI | >=0.165,<1 |
| Dishka | >=1.10,<1.11 |
| Pydantic | >=2.11.2,<3 |
| MCP | FastMCP >=4.2,<5 and Pydantic >=2.12,<3 |

[Package metadata](../pyproject.toml) lists all bounds.

## Package versions

```python
from fastapi_canon import __version__

print(__version__)
```

Before 1.0, a minor release can break. Bound the minor version you tested:

```console
uv add "fastapi-canon~=0.53.0"
```

## Verification scope

| Checked | Scope |
| --- | --- |
| Linux | Python 3.12 to 3.15 |
| Windows | Python 3.14 and 3.15 |
| Dependencies | Lowest and current direct versions in [installed wheels](contributing/development.md#verify-release-artifacts) |
| Databases | SQLite and PostgreSQL |
| New upstream releases | Weekly, within the declared ranges |

## Upstream internals

Canon uses undocumented behavior of these packages:

| Upstream | Internal | Used by |
| --- | --- | --- |
| FastAPI | `app._telemetry` | `otel` |
| FastAPI | `APIRoute.dependant`, `Dependant`, `ModelField` | `inspect_app()` |
| FastAPI | `include_router` event handlers | Router lifespans |
| FastAPI | `iter_route_contexts`, `effective_route_context` | Route paths, handshakes and contract export |
| FastAPI | `solve_dependencies`, `fastapi_inner_astack` | MCP gates and WebRTC |
| FastAPI | `request_params_to_args` | Gate inputs |
| FastAPI | `router.routes` changes before `include_router` | Request scopes |
| FastAPI | `openapi_extra` identity | Endpoint lookup |
| Dishka | Container registry, `__dishka_orig_func__` | Checks and injected routes |
| Dishka | `dishka.integrations.base` | HTTP and WebSocket injection |

Check a specific FastAPI version:

```console
uv run --frozen python scripts/check_telemetry.py --python 3.12 --fastapi VERSION
```
