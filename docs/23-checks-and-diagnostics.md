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

projects = Router(namespace="projects", prefix="/projects")


@projects.get("/{project_id}")
async def get(project_id: int) -> dict[str, int]:
    return {"id": project_id}


composition = Composition(features=(Feature(name="projects", routers=[projects]),))
app = FastAPI()
report = composition.check(app)

for issue in report.issues:
    print(issue.code, issue.message, issue.feature_names, issue.locations)
    print(issue.hint)
```

A check never starts lifespans, resolves services or opens connections. It does
call your provider and router factories, so keep I/O out of them.

`check_app(app)` returns the findings and skipped checks from `build()` and also
checks HTTP and WebSocket routes you added afterwards.

## Findings and coverage

Each `CheckIssue` has a `code`, a `severity` (`error` or `warning`), a `message`
and a `hint`. Each named check ends with one status:

| Status | Meaning |
| --- | --- |
| `passed` | No errors. Warnings are possible. |
| `failed` | Found an error. |
| `skipped` | A prerequisite failed, or Canon cannot inspect this setup. |
| `incomplete` | The check could not produce a valid result. |

`report.has_errors` tells you about errors. `report.complete` is false when a
check was skipped or incomplete.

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
| `canon.mcp.E001` | An HTTP route shadows the MCP endpoint. |
| `canon.mcp.E002` | An MCP auth or middleware factory failed. |
| `canon.mcp.E003` | An MCP extension cannot be configured. |
| `canon.mcp.E004` | Two MCP tools, prompts or resources share [an exposed name](12-mcp.md#a-tool). |
| `canon.mcp.W001` | The root router has gates and a feature mounts a server, but the MCP endpoint has [no authentication](12-mcp.md#authentication). |
| `canon.handlers.E001` | Exception handlers conflict. |
| `canon.errors.E001` | Error catalogs are incompatible. |
| `canon.errors.W001` | An `Error` maps a [broad built-in exception](02-errors.md#define-an-error). |
| `canon.providers.E001` | Provider sources or the Dishka graph are invalid. |
| `canon.providers.E002` | A WebSocket operation or WebRTC session injects a service without a binding in its scope. |
| `canon.providers.E003` | An HTTP or SSE endpoint injects a service that is unavailable in its scope. |
| `canon.providers.E005` | A feature lifespan injects a service without an APP binding. |
| `canon.providers.E006` | An integration binds a dependency that is already supplied. |
| `canon.providers.E007` | A composition middleware injects a service without an APP binding, or also receives it explicitly. |
| `canon.providers.E008` | An MCP tool, resource, prompt or gate injects a service without a binding. |
| `canon.description.E001` | HTTP metadata does not match the error catalog. |
| `canon.contracts.E001` | OpenAPI response contracts cannot be compiled. |
| `canon.contracts.W001` | A raw GET success response has no documented content. |
| `canon.logging.W001` | An `exclude_success` entry matches no route of the built app. |
| `canon.checks.E001` | A feature check failed to return valid findings. |

Run `fastapi-canon explain canon.routing.E002` for an example and a fix.

The checks cover configuration, not behavior. They do not prove that a handler
works. To control which operations are public,
[test their gates](#test-which-operations-are-public).

### Path conflicts

Parameter names and an explicit `str` converter do not make two paths different:

| Routes | Result |
| --- | --- |
| `GET /items/{item_id}` and `GET /items/{other_id:str}` | Conflict |
| `GET /items/{id:int}` and `GET /items/{id:float}` | Allowed |
| `GET /items/latest` and `GET /items/{id}` | Allowed |
| An HTTP and a WebSocket route on one path | Allowed |

## HTTP and SSE endpoint dependency preflight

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

## WebSocket method dependency preflight

Every service a WebSocket method, message stream or WebSocket gate injects needs an APP,
SESSION or REQUEST binding. Register missing services in `Feature(providers=[...])`.

Canon supplies `Connection`, path models and gate values.
Binary streams and sockets are `skipped`.

A [WebRTC session](11-webrtc.md) generator needs an APP or SESSION binding. Its gates
and ICE provider also accept REQUEST.

## MCP dependency preflight

Every service an MCP tool, resource, prompt or one of its gates injects needs an
APP, SESSION or REQUEST binding. Mounted `FastMCP` servers are not checked.

## Inspect the installed composition

```python
from fastapi_canon import inspect_app

description = inspect_app(composition.build(app))
operation = description.operation(get)

assert operation.feature_name == "projects"
assert operation.path == "/projects/{project_id}"
assert operation.methods == ("GET",)

for dependency in operation.dependencies:
    print(dependency.name, dependency.origin)

for problem in operation.errors:
    print(problem.code, problem.status, problem.title, problem.origin)
```

Look up an operation by its endpoint function, or by ID with
`operation_by_id("projects.get")`. Both raise `OperationLookupError` unless
exactly one operation matches. `origin` names the place that declared a
dependency or error, such as `router` or `operation.requires`.

The snapshot covers the routes of your features. `description.service` holds
the configured [service identity](10-observability.md#identify-a-deployment)
or `None`. JSON exports include the service name, version and environment.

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

`websocket_operations` holds methods, message streams, sockets, binary streams and WebRTC sessions.
`mcp_operations` holds router tools, resources and prompts with the exposed `name`,
`kind`, `gates` and `errors`. `inspect_app(app).mcp_endpoints` lists `path` and
`authenticated`.

Plain `Depends` checks, mounted `FastMCP` servers and routes
outside your features are not covered.

## Add a feature check

```python
from fastapi_canon import Feature
from fastapi_canon.diagnostics import CheckContext, CheckIssue


def check_export(context: CheckContext) -> list[CheckIssue]:
    if any(op.operation_id == "reports.export" for op in context.feature.operations):
        return []
    return [
        CheckIssue(
            code="reports.W001",
            severity="warning",
            message="No report export operation is configured.",
            hint="Declare reports.export if report downloads are required.",
        )
    ]


reports = Feature(name="reports", checks=[check_export])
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
| `--config fastapi-canon.toml` | Checks the app in `[checks.composition] app`. Repeat it for [several applications](07-error-checking.md#several-applications). |

Both checks exit with 0 for success, 1 for a policy failure and 2 for invalid
inputs. Read `applications[].report` in the
[JSON output](07-error-checking.md#several-applications), even for a single app.
`inspect` returns the snapshot directly.

### Inspect WebSocket connections

`inspect_app(app).websockets` and `fastapi-canon inspect` list each Canon
WebSocket path with a `kind` of `connection`, `socket` or `binary_stream`.

A `connection` lists its router operations as `methods` and `streams`.
`methods_added_late` holds methods declared after their `Feature` or `Composition`
was created. Declare them earlier so clients can call them.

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
