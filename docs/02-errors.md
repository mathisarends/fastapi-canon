# 2. Errors

Raise a plain exception. Declare public errors per operation. Undeclared failures produce an internal error.

## Define an error

```python
class ProjectMissing(Exception):
    pass
```

```python
# presentation/errors.py
from fastapi_canon.error import NotFound

from app.domain.errors import ProjectMissing

NOT_FOUND = NotFound(ProjectMissing, detail="Choose another project.")
```

| Mapping | Status |
| --- | --- |
| InvalidArgument | 422 |
| Unauthenticated | 401 |
| Forbidden | 403 |
| NotFound | 404 |
| Conflict | 409 |
| RateLimited | 429 |
| Unavailable | 503 |

Canon converts the class name to snake_case without a trailing `Error` or `Exception`.
Keep the published code when renaming an exception.

```python
NOT_FOUND = NotFound(
    ProjectNotFoundError, code="project_missing", detail="Choose another project."
)
```

Clients receive [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html) Problem Details:

```json
{
  "type": "urn:fastapi-canon:problem/project_missing",
  "title": "Project missing",
  "status": 404,
  "detail": "Choose another project.",
  "code": "project_missing"
}
```

Exception messages stay private. To describe one occurrence, pass a function:

```python
NOT_FOUND = NotFound(
    ProjectMissing,
    detail=lambda error: f"Project {error.project_id} does not exist.",
)
```

Map your own exceptions, not `ValueError` or `KeyError`. Mapping those reports bugs as the
caller's mistake (`canon.errors.W001`).

## Group related failures

```python
from fastapi_canon.error import ErrorDeclaration

NOT_FOUND: ErrorDeclaration = NotFound(ProjectMissing, MembershipMissing)
```

```python
from . import errors


@router.get("/{project_id}", raises=[errors.NOT_FOUND])
async def get(project_id: int) -> Project: ...
```

Set `code=` only for individual exceptions.

## Add fields

```python
from dataclasses import dataclass

from fastapi_canon.error import Conflict


@dataclass(frozen=True)
class LimitExceeded:
    limit: int
    current: int


LIMIT_REACHED = Conflict(ProjectLimitReached, data=LimitExceeded)
```

`data=` accepts dataclasses, Pydantic models or converters returning either.
Set `headers=` for response headers.

```python
from fastapi_canon.error import Unauthenticated

LOGIN_REQUIRED = Unauthenticated(LoginRequired, headers={"WWW-Authenticate": "Bearer"})
```

Use `Error` for custom statuses, `type=` or `openapi_headers=`.

```python
from fastapi_canon import Error


class RetryFields(BaseModel):
    retry_after: int


def retry_fields(error: ProjectQuotaReached) -> RetryFields:
    return RetryFields(retry_after=error.seconds)


RATE_LIMITED = Error(
    error=ProjectQuotaReached,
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

Canon reads the schema from the return annotation. Without one, pass
`extensions_model=RetryFields`.

## Declare where it can happen

```python
# presentation/router.py
from fastapi_canon import Router

from . import errors

project = Router(
    prefix="/projects/{project_id}", namespace="projects", raises=[errors.NOT_FOUND]
)


@project.get("")
async def get_project(project_id: int) -> Project: ...


@project.sse.get("/events")
async def events(project_id: int) -> AsyncIterator[ProjectEvent]: ...


@project.ws.method()
async def cancel(project_id: int) -> None: ...
```

- Shared by a router: `Router(raises=[...])`
- Raised by an access check: [`@gate(raises=[...])`](15-authentication.md)
- For global HTTP dependencies, set `Feature(raises=[...])` on each affected feature.
  This covers HTTP responses, including SSE setup. Declare generator errors on the router or operation.

Set the problem type prefix once:

```python
Application(
    features=..., errors=ErrorOptions(type_base="https://api.example.com/problems")
)
```

## Keep FastAPI's responses

Canon also turns validation errors, `HTTPException` and unhandled exceptions into problems.
Opt out on `ErrorOptions`:

| Flag | With `False` |
| --- | --- |
| `include_validation_errors` | FastAPI's 422 response |
| `include_http_exceptions` | FastAPI's `HTTPException` response. Omit `http_statuses=` and [ignore `errors/prefer-error-declaration` for affected files](25-structure.md#customize-selected-rules). |
| `include_unhandled_errors` | No handler for `Exception` |

For normalized exceptions, declare `http_statuses=[401, 403]` on a router or operation.

FastAPI exception handlers do not suppress [CAN002](07-error-checking.md#findings-and-ci).

```python
app.add_exception_handler(LegacyFailure, legacy_response)
application.build(app)
```

## Built-in errors

| Code | Meaning |
| --- | --- |
| `validation_error` | Invalid request inputs. Inspect each entry in `issues`. |
| `internal_error` | The server could not complete the operation. Check the server logs. |

```json
{"path": ["body", "people", 0, "age"], "code": "too_small", "message": "Value too small", "limit": 0, "exclusive": true}
```

| Member | Sent for |
| --- | --- |
| `limit` | A missed minimum or maximum length or number |
| `exclusive` | `gt` and `lt`, where the limit itself is not allowed |

`path` starts with `body`, `query`, `header`, `path`, `cookie`, `params` (JSON-RPC) or
`arguments` (MCP). Union tags are left out: a bad `account_id` in a tagged `bank` variant is
`["body", "account_id"]`.

| Transport | Read `issues` from |
| --- | --- |
| HTTP, SSE | The 422 problem |
| WebSocket | `error.data.details.issues` |
| MCP | The JSON error message |
| TypeScript SDK | [Typed input fields](26-typescript-client.md#show-validation-errors-in-a-form) |

## Describe invalid input

```python
from pydantic_core import PydanticCustomError


def weekday(day: date) -> date:
    if day.weekday() > 4:
        raise PydanticCustomError("weekday", "Choose a weekday")  # issue message
    return day


class Booking(BaseModel):
    day: Annotated[date, AfterValidator(weekday)]
```

| Raised in a validator | `message` in the issue |
| --- | --- |
| `PydanticCustomError` with its own type and no context | Your text. Leave the input out. |
| `PydanticCustomError` with a context, `ValueError` | `Invalid value`, because the text can repeat the input |

## A readiness 503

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
| HTTP handler, gate or dependency, including SSE setup | `application/problem+json` response |
| SSE generator, even before its first `yield` | A final `canon.problem` event |
| WebSocket handshake | The problem response, or a close with `code` as the reason |
| WebSocket call | JSON-RPC error with `error.data.problem` |
| Socket or binary stream | [Close](websockets/03-connections-and-lifecycle.md#report-connection-failures) with `code` as the reason, up to 123 UTF-8 bytes |
| [MCP tool](12-mcp.md#errors) | Tool error with `code` and `detail` |

Branch on `code`. Titles and details can change. [Generated clients](06-codegen.md#errors-in-clients)
raise `ApiError` with `error.code`.

## Inspect a mapping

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

---

Previous: [1. Quickstart](01-quickstart.md) · [Docs](README.md) · Next: [3. Streaming](03-streaming.md)
