# 23. Checks and diagnostics

| Question | Use |
| --- | --- |
| Is my composition configured correctly? | `composition.check(app)` or `fastapi-canon check composition` |
| What did Canon install? | `inspect_app(app)` or `fastapi-canon inspect` |
| What does this code mean? | `fastapi-canon explain CODE` |
| Are all raised errors declared? | [`fastapi-canon check errors`](07-error-checking.md) |

## Check before installation

`composition.build(app)` runs these checks and raises `FeatureConfigurationError`
on an error. Call `check` to read the findings without installing anything:

```python
from fastapi import FastAPI
from fastapi_canon import Composition, Feature, Router
from fastapi_canon.diagnostics import CheckReport

projects = Router(namespace="projects", prefix="/projects")


@projects.get("/{project_id}")
async def get(project_id: int) -> dict[str, int]:
    return {"id": project_id}


composition = Composition(features=(Feature(name="projects", routers=[projects]),))
app = FastAPI()
report: CheckReport = composition.check(app)

for issue in report.issues:
    print(issue.code, issue.message, issue.feature_names, issue.locations)
    print(issue.hint)
```

A check never starts lifespans, resolves services or opens connections. It does
call your provider and router factories, so keep I/O out of them.

`check_app(app)` returns the findings and skipped checks from `build()` and also
checks HTTP and WebSocket routes you added afterwards.

## Findings and coverage

Read `report.issues` for each `CheckIssue` with its `code`, `severity`,
`message` and `hint`. Each `CheckResult` in `report.checks` has a status.

| Status | Meaning |
| --- | --- |
| `passed` | No errors. Warnings are possible. |
| `failed` | Found an error. |
| `skipped` | A prerequisite failed, or Canon cannot inspect this setup. |
| `incomplete` | The check could not produce a valid result. |

`report.has_errors` tells you about errors. `report.complete` is false when a
check was skipped or incomplete.

Group built-in checks by the area before the first dot or colon in `name`.
For example, `providers.webrtc:trackers:/watch` checks service bindings.
Use `issue.code` to select the exact diagnostic.

| Code | Problem |
| --- | --- |
| `canon.composition.E001` | Installation timing, a conflicting installation or integration options. |
| `canon.integrations.E001` | A feature part needs an integration that is not enabled. |
| `canon.integrations.E002` | An integration failed to prepare. |
| `canon.database.E001` | Check [table ownership](09-database.md#configuration-and-ownership), naming conventions, foreign keys and schema selection. |
| `canon.database.W001` | A message stream [keeps a database session open](integrations/websockets/02-message-streams.md#database-work-in-a-stream). |
| `canon.routing.E001` | A router is contributed twice or a router factory is invalid. |
| `canon.routing.E002` | Duplicate HTTP operation IDs. |
| `canon.routing.E003` | Two HTTP routes share a method and path. |
| `canon.routing.E004` | Two WebSocket routes share a path. |
| `canon.mcp.E001` | An HTTP route shadows the MCP endpoint or an OAuth discovery route. |
| `canon.mcp.E002` | MCP authentication, discovery routes or middleware failed to initialize. |
| `canon.mcp.E003` | An MCP extension cannot be configured. |
| `canon.mcp.E004` | Two MCP tools, prompts or resources share [an exposed name](12-mcp.md#a-tool). |
| `canon.mcp.W001` | The root router has gates and a feature mounts a server, but the MCP endpoint has [no authentication](12-mcp.md#authentication). |
| `canon.handlers.E001` | Exception handlers conflict. |
| `canon.errors.E001` | Error catalogs are incompatible. |
| `canon.errors.W001` | An `Error` maps a [broad built-in exception](02-errors.md#define-an-error). |
| `canon.providers.E001` | Provider sources or the Dishka graph are invalid. |
| `canon.providers.E002` | A WebSocket method, message stream or gate lacks a service binding. |
| `canon.providers.E003` | An HTTP or SSE endpoint injects a service that is unavailable in its scope. |
| `canon.providers.E004` | A WebRTC session, gate or ICE provider lacks a service binding. |
| `canon.providers.E005` | A feature lifespan injects a service without an APP binding. |
| `canon.providers.E006` | An integration binds a dependency that is already supplied. |
| `canon.providers.E007` | A composition middleware injects a service without an APP binding, or also receives it explicitly. |
| `canon.providers.E008` | An MCP tool, resource, prompt or gate injects a service without a binding. |
| `canon.description.E001` | HTTP metadata does not match the error catalog. |
| `canon.contracts.E001` | OpenAPI response contracts cannot be compiled. |
| `canon.contracts.W001` | A raw GET success response has no documented content. |
| `canon.logging.W001` | An `exclude_success` entry matches no route of the built app. |
| `canon.checks.E001` | A feature check failed to return valid findings. |

Use `fastapi-canon explain canon.routing.E002` for a fix.
[Test gates](#test-which-operations-are-public) to check public access.

### Path conflicts

Parameter names and an explicit `str` converter do not make two paths different:

| Routes | Result |
| --- | --- |
| `GET /items/{item_id}` and `GET /items/{other_id:str}` | Conflict |
| `GET /items/{id:int}` and `GET /items/{id:float}` | Allowed |
| `GET /items/latest` and `GET /items/{id}` | Allowed |
| An HTTP and a WebSocket route on one path | Allowed |

## HTTP and SSE endpoint dependency checks

Canon checks that every `Inject[T]` in an endpoint, dependency or
[gate](05-composition.md#access-gates) has a binding in the right scope:

| Where you inject | Allowed scopes |
| --- | --- |
| HTTP endpoint, dependency or gate | APP, SESSION, REQUEST |
| Body of an SSE stream | APP |

An SSE body runs after the HTTP request scope has closed. Inject a
[`ServiceScope`](09-database.md#short-scopes-for-workers-and-streams) to open
short REQUEST scopes inside the stream. Values from
[gates](05-composition.md#access-gates) stay available.

Containers you installed yourself and route classes with their own injection are
`skipped`. Routes that inject nothing need no check.

## WebSocket method dependency checks

WebSocket methods, message streams and gates accept APP, SESSION or REQUEST
bindings in `Feature(providers=[...])`. Canon supplies `Connection`, path models
and gate values. Binary streams and sockets are `skipped`.

## WebRTC dependency checks

[WebRTC sessions](11-webrtc.md) require APP or SESSION services.
Gates and ICE providers also accept REQUEST.

## MCP dependency checks

MCP operations and gates accept APP, SESSION or REQUEST bindings.
Canon skips mounted `FastMCP` servers.

## Inspect the installed composition

```python
from fastapi_canon import inspect_app
from fastapi_canon.diagnostics import CompositionInfo, OperationInfo

description: CompositionInfo = inspect_app(composition.build(app))
operation: OperationInfo = description.operation(get)

assert operation.feature_name == "projects"
assert operation.path == "/projects/{project_id}"
assert operation.methods == ("GET",)

for dependency in operation.dependencies:
    print(dependency.name, dependency.origin)

for problem in operation.errors:
    print(problem.code, problem.status, problem.title, problem.origin)
```

Look up an endpoint or call `description.operation_by_id("projects.get")`.
Both raise `OperationLookupError` unless exactly one operation matches.
Read `DependencyInfo.origin` or `ErrorInfo.origin` to find the declaration,
such as `router` or `operation.requires`.

`description.features` lists `FeatureInfo` records. `description.service`
holds the [service identity](10-observability.md#identify-a-deployment)
or `None`.

## Test which operations are public

`operation.gates` lists the [gates](05-composition.md#access-gates) an operation
runs, in order and including inherited ones. This test fails when someone adds an
operation without a gate:

```python
def test_only_these_operations_are_public() -> None:
    features = inspect_app(app).features
    public = {
        operation.operation_id
        for feature in features
        for operation in (*feature.operations, *feature.websocket_operations)
        if not operation.gates
    }
    public_mcp = {
        operation.name
        for feature in features
        for operation in feature.mcp_operations
        if not operation.gates
    }
    assert public == {"health.get", "auth.login"}
    assert public_mcp == {"catalog_search"}
```

- `websocket_operations` covers methods, message streams, sockets, binary streams
  and WebRTC sessions.
- `mcp_operations` lists `McpOperationInfo` records. Filter by `kind`
  (`McpKind`) and inspect `name`, `gates` and `errors`.
- `description.mcp_endpoints` gives each `McpEndpointInfo` with `path` and
  `authenticated`.

Check plain `Depends`, mounted `FastMCP` servers and routes outside features separately.

## Add a feature check

```python
from fastapi_canon import Feature
from fastapi_canon.diagnostics import (
    CheckContext,
    CheckIssue,
    FeatureCheck,
    qualified_name,
)


def check_export(context: CheckContext) -> list[CheckIssue]:
    if any(op.operation_id == "reports.export" for op in context.feature.operations):
        return []
    return [
        CheckIssue(
            code="reports.W001",
            locations=(qualified_name(check_export),),
            severity="warning",
            message="No report export operation is configured.",
            hint="Declare reports.export if report downloads are required.",
        )
    ]


checks: list[FeatureCheck] = [check_export]
reports = Feature(name="reports", checks=checks)
```

Keep checks synchronous and free of I/O, and use your own code prefix. A check
that raises prevents installation.

## CLI and JSON

```console
fastapi-canon check composition --composition app.bootstrap:composition
fastapi-canon check composition --app app.main:create_app --require-complete --format json
fastapi-canon inspect --app app.main:app --format json
```

Follow the [application target rules](22-contracts.md#application-target-rules).

| Option | Effect |
| --- | --- |
| `--fail-on warning` | Warnings also exit with 1. The default is `error`. |
| `--require-complete` | Skipped or incomplete checks exit with 1. |
| `--config fastapi-canon.toml` | Reads `checks.composition.app`, then `app`, then `codegen.app`. `--app` overrides the target and keeps the configured check policy, including when the file is discovered automatically. Repeat `--config` for [several applications](07-error-checking.md#several-applications). |

Both checks exit with 0 for success, 1 for a policy failure and 2 for invalid
inputs. Read `applications[].report` in the
[JSON output](07-error-checking.md#several-applications), even for a single app.
`inspect` returns the snapshot directly.

### Inspect WebSocket connections

Read `inspect_app(app).websockets` for `WebSocketInfo` records with `path` and
`kind` (`connection`, `socket` or `binary_stream`).
Each connection lists `methods` and `streams`.
Declare `methods_added_late` before creating the `Feature` or `Composition`
so clients can call them.

## Explain diagnostic codes

```console
fastapi-canon explain CAN001
fastapi-canon explain canon.routing.E002 --format json
```

`explain` works offline and prints the meaning, an example, a fix and the guide
to read. Unknown codes exit with 2. Your own codes are explained by their `hint`.

| Family | Guide |
| --- | --- |
| `CAN001` to `CAN004` | [Error checking](07-error-checking.md) |
| `canon.*` | [Findings and coverage](#findings-and-coverage) |
| `CANON-029-*` | [Upgrading to 0.29](24-upgrading.md#upgrade-to-0290) |
| `CANON-030-SKILL-NAME` | [Upgrading to 0.30](24-upgrading.md#upgrade-to-0300) |
