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

Static fields go in `extensions=`. For per-occurrence fields, return a Pydantic
model from a renderer; it becomes the documented schema:

```python
class RetryFields(BaseModel):
    retry_after: int


def retry_fields(error: RateLimited) -> RetryFields:
    return RetryFields(retry_after=error.seconds)


rate_limited = Error(
    error=RateLimited,
    status=429,
    code="rate_limited",
    extensions=retry_fields,
    headers={"Retry-After": "60"},
)
```

Static `headers=` are documented in OpenAPI automatically.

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

Use the wire field names and array indices in `path` to locate the input. The first
segment identifies the source, such as `body`, `query`, `header`, `path`, `cookie`,
`params` for JSON-RPC or `arguments` for MCP. Custom validator text and rejected
values stay out of the issue.

JSON-RPC keeps its numeric `error.code`. Read `error.data.code` and
`error.data.details.issues` for invalid parameters. MCP returns `code` and `issues`
in the JSON error message. A socket close can carry just the Canon code as its reason.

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

[Generated clients](06-codegen.md#errors-in-clients) raise `ProblemError`.
Branch on `error.problem.code` or `error.problem.type`. Titles and details
can change.

Compare all three transports in the runnable
[`examples/canonical_errors`](../examples/canonical_errors/app.py).

---

Previous: [1. Quickstart](01-quickstart.md) · [Learning path](README.md) · Next: [3. Streaming](03-streaming.md)
