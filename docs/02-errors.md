# 2. Errors

Map a Python exception to [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html)
Problem Details once and reuse the mapping across transports.

## Define an error

In `app/domain/errors.py`, define a plain exception. The domain needs no Canon
import, decorator or base class.

```python
class ProjectMissing(Exception):
    pass
```

In `app/presentation/errors.py`, choose what clients see.

```python
from fastapi_canon import Error

from app.domain.errors import ProjectMissing

project_missing = Error(
    error=ProjectMissing,
    status=404,
    code="project_missing",
    detail="Choose another project.",
)
```

`title` defaults to the code in words (`Project missing`). Use `detail` and
extensions for public information. Exception messages stay private.

`Error` requires keyword arguments, including `error=`.

Map exceptions your application owns. Internal bugs also raise `ValueError` or
`KeyError`, so mapping one reports a bug as the caller's mistake, and `detail=str`
publishes its message. Canon warns with `canon.errors.W001`.
To describe one occurrence, pass a function to `detail=`:

```python
project_missing = Error(
    error=ProjectMissing,
    status=404,
    code="project_missing",
    detail=lambda error: f"Project {error.project_id} does not exist.",
)
```

## Add fields

Pass fixed values in `extensions=` or return a Pydantic model for each occurrence.
Document a dynamic response header with `openapi_headers=`.

```python
class RetryFields(BaseModel):
    retry_after: int


def retry_fields(error: RateLimited) -> RetryFields:
    return RetryFields(retry_after=error.seconds)


rate_limited = Error(
    error=RateLimited,
    status=429,
    code="rate_limited",
    type="urn:projects:rate-limit",
    extensions=retry_fields,
    headers=lambda error: {"Retry-After": str(error.seconds)},
    openapi_headers={"Retry-After": {"schema": {"type": "integer"}}},
    description="Wait for the next request window.",
    schema_name="ProjectRateLimit",
    example={
        "type": "urn:projects:rate-limit",
        "status": 429,
        "title": "Rate limited",
        "code": "rate_limited",
        "retry_after": 60,
    },
)
```

Canon infers the extension schema from the return annotation. Pass
`extensions_model=RetryFields` alongside `extensions=` if the renderer lacks one.
Static `headers=` appear in OpenAPI automatically. Use `type=` for an absolute
problem URI, `description=` for the response, `schema_name=` for its component
and `example=` for a complete problem that matches the mapping.

## Declare where it can happen

```python
from fastapi_canon import Router

project = Router(
    prefix="/projects/{project_id}", namespace="projects", raises=[project_missing]
)


@project.get("")
async def get_project(project_id: int) -> Project: ...


@project.get("/events", response_class=EventSourceResponse)
async def events(project_id: int) -> AsyncIterator[ProjectEvent]: ...


@project.ws.method()
async def cancel(project_id: int) -> None: ...
```

`raises=` registers the mapping and documents it in OpenAPI. Put a shared
lookup or permission check and its errors on an [access gate](05-composition.md#access-gates).
Use router-level `raises=` when only the errors are shared. Add errors specific
to one operation on its decorator.

Use `Feature(raises=[...])` for runtime mappings such as global dependency
failures. The problem schemas appear in OpenAPI under `components.schemas`.
Use `raises=` to link them to an operation's responses so generated clients
can identify its specific problem types.

Set the problem type prefix once:

```python
Composition(
    features=..., errors=ErrorOptions(type_base="https://api.example.com/problems")
)
```

Canon also turns validation errors, `HTTPException` and unhandled exceptions
into problems. Switch one off on `ErrorOptions` to keep FastAPI's response or
your own handler:

| Flag | With `False` |
| --- | --- |
| `include_validation_errors` | FastAPI's 422 response |
| `include_http_exceptions` | FastAPI's `HTTPException` response |
| `include_unhandled_errors` | No handler for `Exception` |

For a FastAPI `HTTPException`, set `http_statuses=[401, 403]` on a router or
operation to include its possible responses in OpenAPI. For a custom response
format, register a FastAPI handler with
`Feature(name="legacy", exception_handlers={LegacyFailure: legacy_response})`.
It applies across the app. Give each exception one handler.

## Inspect a mapping

Look up an exception in the installed catalog when testing a custom integration.

```python
from fastapi_canon.error import AnyError, ErrorCatalog, Problem, installed_catalog

catalog: ErrorCatalog | None = installed_catalog(app)
assert catalog is not None
mapping: AnyError | None = catalog.resolve(ProjectMissing())
assert mapping is not None
problem = Problem.model_validate(response.json())
assert problem.code == mapping.code
assert problem.type == catalog.type_uri_for(mapping)
```

## Built-in errors

Branch on the Canon code across HTTP, SSE, WebSocket operations and MCP.

| Code | Meaning |
| --- | --- |
| `validation_error` | Invalid request inputs. Inspect each entry in `issues`. |
| `internal_error` | The server could not complete the operation. Check the server logs. |

For a rejected HTTP request, read `issues` from the 422 problem. A bad field in
a list can produce this entry.

```json
{"path": ["body", "people", 0, "age"], "code": "invalid_integer", "message": "Expected an integer"}
```

Read `path` as a source followed by wire keys and array indices. Sources include
`body`, `query`, `header`, `path`, `cookie`, `params` for JSON-RPC and `arguments`
for MCP. Union type names, validator text and rejected values stay out of the issue.

For `{"kind": "bank", "bank": "ABC", "account_id": "bad"}`, highlight
`["body", "account_id"]` when the account number must be an integer.

Check for `invalid_format` on date and time
inputs, and `invalid_email` on email addresses.

JSON-RPC keeps its numeric `error.code`. Read `error.data.code` and
`error.data.details.issues` for invalid parameters. MCP returns `code` and `issues`
in the JSON error message.

An invalid WebSocket handshake returns a 422 problem when the server supports
HTTP denials. Otherwise the app closes with 1008 and `validation_error`.
A server can turn a pre-accept close into an HTTP 403.

## A readiness 503

A readiness route answers 503 with its own body. Declare it, or OpenAPI and
generated clients only know the 200:

```python
@health.get("/ready", responses={503: {"model": Health}})
async def ready(response: Response, probe: Inject[DatabaseProbe]) -> Health:
    if await probe.reachable():
        return Health(status="ok")
    response.status_code = 503
    return Health(status="unavailable")
```

Mount it [outside the shared prefix](05-composition.md#health-and-readiness-routes).

## What the client receives

| Where it fails | What is sent |
| --- | --- |
| HTTP route, or SSE before the first event | `application/problem+json` response |
| SSE after the event stream started | a terminal `canon.problem` event |
| WebSocket handshake | `application/problem+json` response where the server supports it, otherwise a close with `code` as the reason |
| Dedicated binary stream or socket after acceptance | [WebSocket close](integrations/websockets/03-connections-and-lifecycle.md#report-connection-failures) with `code` as the reason |
| Message stream rejected during open | JSON-RPC error before a stream ID is issued |
| WebSocket method | JSON-RPC error with the problem in `error.data.problem` |
| [MCP tool](12-mcp.md#errors) | tool error with `code`, `detail` and extensions as JSON |

Catch `ApiError` in [generated clients](06-codegen.md#errors-in-clients)
and branch on `error.code`. Titles and details can change.

Compare all three transports in the runnable
[`examples/canonical_errors`](../examples/canonical_errors/app.py).

---

Previous: [1. Quickstart](01-quickstart.md) · [Learning path](README.md) · Next: [3. Streaming](03-streaming.md)
