# 23. Checks and diagnostics

```console
fastapi-canon check composition
fastapi-canon check composition --app app.main:app --require-complete --format json
fastapi-canon inspect --app app.main:app --format json
```

| Question | Command |
| --- | --- |
| Does my feature follow project conventions? | [`fastapi-canon check structure`](25-structure.md) |
| Is my composition correct? | `fastapi-canon check composition` |
| Do all configured checks pass? | `fastapi-canon check` |
| Do those that never import my app pass? | `fastapi-canon check --static` |
| What is installed? | `fastapi-canon inspect` |
| Are all raised errors declared? | [`fastapi-canon check errors`](07-error-checking.md) |
| What does a code mean? | `fastapi-canon explain CODE` |

## CLI and JSON

```toml
# fastapi-canon.toml
app = "app.main:app"
workers = ["app.scheduler:scheduler"]

[checks.composition]
fail-on = "warning"  # error or warning
require-complete = true
```

| Option | Effect |
| --- | --- |
| `--fail-on warning` | Warnings also exit 1 |
| `--require-complete` | Skipped or incomplete checks exit 1 |
| `--config fastapi-canon.toml` | Read the [app target](22-contracts.md#application-target-rules) and policy. Repeatable. |
| `--format json` | One report per application under `applications` |

`--app` checks one `Application`, [`Worker`](13-background.md#run-a-worker) or FastAPI app
instead. Invalid input exits 2.

## Check before installation

`application.build(app)` runs these checks and raises `FeatureConfigurationError`. `check` only
reports:

```python
from fastapi import FastAPI
from fastapi_canon import Application, Feature, Router
from fastapi_canon.diagnostics import CheckReport

projects = Router(namespace="projects", prefix="/projects")


@projects.get("/{project_id}")
async def get(project_id: int) -> dict[str, int]:
    return {"id": project_id}


application = Application(features=(Feature(name="projects", routers=[projects]),))
app = FastAPI()
report: CheckReport = application.check(app)

for issue in report.issues:
    print(issue.code, issue.message, issue.feature_names, issue.locations)
    print(issue.hint)
```

`check_app(app)` also covers routes you added after `build()`.

## Find forgotten routers and features

```toml
# fastapi-canon.toml
app = "app.main:app"

[checks.composition]
require-installed = ["app.features"]
```

```python
# app/features/orders/refunds.py
router = Router(prefix="/refunds")  # No Feature lists it.
```

```text
canon.composition.E002: Router 'router' in app.features.orders.refunds is not installed in app.main:app
  app/features/orders/refunds.py:4
```

Covers module-level `Router(...)` and `Feature(...)`, including imports re-exported
within the application package. Features of a configured worker count, their routers do
not. `--app` with another target skips this check.

## Require access gates

```toml
[checks.composition]
require-gates = true
public-operations = ["health.get", "auth.login"]
public-mcp-operations = ["catalog_search", "mount:help"]
```

```text
canon.composition.E003: Operation 'orders.refund' (POST /orders/{order_id}/refund) has no gate
  Features: orders
  app/features/orders/router.py:12
  Hint: Add requires= to the operation or its router, or list 'orders.refund' under public-operations.
composition.gates: failed
```

Covers every transport, routes added on the app and the routers of configured workers.
Listed operations that have a gate or no longer exist also fail. `Mcp(auth=...)` protects
all MCP operations. `--app` skips this check unless it selects the only configured target.

List public MCP mounts as `mount:namespace`. FastAPI docs, `add_route()` and other ASGI mounts
are excluded.

## Findings and coverage

Each `CheckIssue` has a `code`, `severity`, `message` and `hint`. Each `CheckResult` in
`report.checks` has a status:

| Status | Meaning |
| --- | --- |
| `passed` | No errors. Warnings are possible. |
| `failed` | Found an error. |
| `skipped` | A prerequisite failed, or Canon cannot inspect this setup. See `reason`. |
| `incomplete` | The check could not produce a valid result. |

Look up a code:

```console
fastapi-canon explain canon.routing.E002
```

| Codes | Area |
| --- | --- |
| `canon.composition`, `canon.integrations` | Installation and integrations |
| `canon.routing`, `canon.errors` | Routers and error catalogs |
| `canon.providers` | Missing Dishka bindings and wrong scopes |
| `canon.contracts`, `canon.description` | OpenAPI responses and security schemes |
| `canon.database`, `canon.mcp`, `canon.logging` | The integration of that name |

### Path conflicts

| Routes | Result |
| --- | --- |
| `GET /items/{item_id}` and `GET /items/{other_id:str}` | Conflict |
| `GET /items/{id:int}` and `GET /items/{id:float}` | Allowed |
| `GET /items/latest` and `GET /items/{id}` | Allowed |
| An HTTP and a WebSocket route on one path | Allowed |

## HTTP and SSE endpoint dependency checks

| Where you inject | Allowed scopes |
| --- | --- |
| HTTP endpoint, dependency or gate | APP, SESSION, REQUEST |
| Body of an SSE stream | APP |

Use [`Inject[Scoped[T]]`](09-database.md#short-scopes-for-workers-and-streams) in an SSE body.

## WebSocket method dependency checks

Methods, message streams, `@router.socket`, `@router.stream` and gates accept APP, SESSION and
REQUEST. Native `@router.websocket` routes and `Router(dependencies=[...])` accept APP
and SESSION.

## WebRTC dependency checks

Sessions accept APP and SESSION. Gates and ICE providers also accept REQUEST.

## MCP dependency checks

Operations and mount gates accept APP, SESSION and REQUEST. Mounted handlers are skipped.

## Inspect the installed composition

```python
from fastapi_canon import inspect_app
from fastapi_canon.diagnostics import CompositionInfo, OperationInfo

description: CompositionInfo = inspect_app(application.build(app))
operation: OperationInfo = description.operation(get)

assert operation.feature_name == "projects"
assert operation.path == "/projects/{project_id}"
assert operation.methods == ("GET",)

for dependency in operation.dependencies:
    print(dependency.name, dependency.origin)

for problem in operation.errors:
    print(problem.code, problem.status, problem.title, problem.origin)
```

```python
description.operation(get)  # HTTP endpoints
description.operation_by_id("projects.get")  # HTTP, WebSocket and WebRTC
```

Both raise `OperationLookupError` unless exactly one matches.

| Read | For |
| --- | --- |
| `operation.dependencies`, `operation.errors` | `DependencyInfo` and `ErrorInfo` with their `origin` |
| `description.features` | `FeatureInfo` records, and `<application>` for routes added on the app |
| `feature.operations`, `feature.websocket_operations` | `OperationInfo` for HTTP, and for WebSocket and WebRTC |
| `feature.providers` | Provider names to compare with `qualified_name(ProjectProvider)` |
| `feature.mcp_operations` | `McpOperationInfo` with `kind` (`McpKind`), `name`, `gates` |
| `description.mcp_endpoints` | `McpEndpointInfo` with `path`, `authenticated`, `mounts` |
| `endpoint.mounts` | `McpMountInfo` with `feature_name`, `namespace`, `gates` |

### Inspect WebSocket connections

```python
for connection in inspect_app(app).websockets:  # WebSocketInfo
    print(connection.path, connection.kind, connection.methods, connection.streams)
    assert not connection.methods_added_late  # declare these before the Feature
```

### Test which gate protects a path

```python
def test_admin_operations_require_an_admin() -> None:
    operations = inspect_app(app).operations
    admin = [item for item in operations if item.path.startswith("/admin/")]
    assert admin
    assert all("admin" in item.gates for item in admin)
```
