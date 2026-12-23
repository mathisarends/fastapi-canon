# 20. Routers

Group routes with `Router` and `WebSocket` from `fastapi_canon`.

| Declaration | Endpoint behavior |
| --- | --- |
| `@router.get(...)`, `post(...)`, etc. | HTTP with Canon error/success contracts |
| `@router.get(..., response_class=EventSourceResponse)` | Typed HTTP event stream, terminal problems and completion |
| `router.include_websocket(socket)` | JSON-RPC methods and message streams over one WebSocket |
| `@router.stream(path)` | A binary stream on its own WebSocket; the signature sets the direction |
| `@router.socket(path)` | A typed or raw message socket on its own WebSocket |
| `@router.websocket(...)` | Native FastAPI WebSocket handler and application protocol |

## Include several routers

```python
from fastapi_canon import Feature, Router

settings = Router(raises=[USER_NOT_ACTIVE, DREAMING_JOB_NOT_FOUND])
settings.get("/settings")(get_settings)
settings.put("/settings")(update_settings)

router = Router(
    prefix="/memories",
    tags=["memory"],
    requires=signed_in,
    raises=[AUTH_NOT_CONFIGURED, *MEMORY_ERRORS],
    include=[settings],
)
router.get("/")(list_memories)

memory = Feature(name="memory", routers=[router])
```

Register only the parent. Children inherit its prefix, tags, gates and errors.
Only `/memories/settings` adds the two settings errors. For one operation,
put `raises=` on its decorator.

`router.include_routers(a, b, tags=["shared"])` includes both routers in order.

## Typed HTTP options

Type wrappers with `RouteOptions`, `APIRouteOptions`, `RouterOptions` and
`IncludeRouterOptions` from `fastapi_canon`.

```python
router = Router(namespace="projects", prefix="/v1", redirect_slashes=False)


@router.get("/projects")
async def list_projects() -> list[str]:
    return ["canon"]
```

FastAPI infers `list[str]` from the return type. Override `response_model`
for a different public schema. Even POST defaults to 200. Use
`status_code=201` for Created.

Register all routes before building the application.

## Typed callable endpoints

`Inject[T]` works in functions, callable instances, bound methods,
`functools.partial` and FastAPI dependency functions. Injected values stay out of
the public request schema.

```python
from functools import partial

from dishka import Provider, Scope
from fastapi import FastAPI
from fastapi_canon import Composition, Feature, Inject, Router


class Store:
    async def read(self) -> str:
        return "ok"


class Read:
    async def __call__(self, store: Inject[Store]) -> str:
        return await store.read()


async def read_prefixed(prefix: str, store: Inject[Store]) -> str:
    return prefix + await store.read()


router = Router()
router.get("/read", operation_id="store.read")(Read())
router.get("/cached", operation_id="store.cached")(partial(read_prefixed, "cached:"))
bindings = Provider()
bindings.provide(Store, scope=Scope.REQUEST)
app = Composition(
    features=[Feature(name="store", routers=[router], providers=[bindings])]
).build(FastAPI())
```

- Give every remaining parameter a name. Wrap functions that take `*args` or
  positional-only arguments.
- A custom `route_class` replaces Canon's injection.
- The [dependency preflight](23-checks-and-diagnostics.md#http-and-sse-endpoint-dependency-preflight)
  reports missing bindings before startup.

## Automatic HTTP and SSE operation names

Declare a stable namespace once per router. Canon derives an omitted
`operation_id` from the endpoint function name:

```python
from collections.abc import AsyncIterator

from fastapi.sse import EventSourceResponse

from fastapi_canon import Router


router = Router(namespace="projects", prefix="/projects")


@router.get("/{project_id}")
async def get(project_id: int) -> int:
    return project_id


@router.get("/{project_id}/events", response_class=EventSourceResponse)
async def events(project_id: int) -> AsyncIterator[int]:
    yield project_id
```

These operations are named `projects.get` and `projects.events`. In generated
clients they become `client.projects.get()` and `client.projects.events()`.

- An explicit `operation_id=` always wins. Set one when the public name must
  survive a Python rename.
- Without a namespace, the ID is the function name.
- URL prefixes, methods, tags and `Feature.name` do not affect the ID.
- Included Canon routers keep their own namespace.
- A custom `generate_unique_id_function=` replaces this rule.

IDs must be unique. Canon rejects duplicates when you build the app instead of
adding suffixes. Find them early with:

```console
fastapi-canon check composition app:composition
```

A route with `response_class=EventSourceResponse` infers its event model, so it
rejects `response_model=` and `response=`.

## Mount a WebSocket on a router

Use `router.include_websocket(socket)` to inherit the
router's prefix, dependencies and access gates. Register the router once
with the feature. For an independent path, use
[`Feature(sockets=[socket])`](04-websockets.md).

```python
from typing import Annotated

from fastapi import FastAPI, Path

from fastapi_canon import Composition, Feature, Router, WebSocket, WebSocketNamespace

projects = WebSocketNamespace("projects")
tasks = WebSocketNamespace("tasks")


@projects.method()
async def rename(title: str, project_id: Annotated[int, Path()]) -> str:
    return f"{project_id}: {title}"


@tasks.method()
async def create() -> str:
    return "created"


router = Router(prefix="/projects")
socket = WebSocket("/{project_id}/session", namespaces=[projects, tasks])
router.include_websocket(socket)

app = Composition(features=[Feature(name="projects", routers=[router])]).build(
    FastAPI()
)
```

One connection to `/projects/42/session` provides `projects.rename` and
`tasks.create`:

```json
{"jsonrpc":"2.0","id":1,"method":"projects.rename","params":{"title":"Updated"}}
```

`Path()` reads a variable from the mounted URL. Canon validates it before
accepting the connection. Other arguments follow the
[WebSocket parameter rules](integrations/websockets/01-services.md#define-a-method).

For separate paths, give each namespace its own socket.

```python
projects = WebSocketNamespace("projects")
socket = WebSocket("/{project_id}/session", namespaces=[projects])
tasks = WebSocketNamespace("tasks")
tasks_socket = WebSocket("/{project_id}/tasks/session", namespaces=[tasks])
```

Each connection has its own limits, pending requests and message streams. Pass
`name=` when a contract needs a stable endpoint name. See
[dependency lifetimes](integrations/websockets/06-dependencies.md).

## Message streams on the same connection

Declare JSON streams before including the socket.

```python
@projects.stream("events")
async def project_events() -> AsyncIterator[str]:
    yield "updated"
```

Cancelling one stream leaves the other streams and methods available. Declare
binary transfers and sockets on the router, each with its own path:

```python
@router.stream("/{project_id}/preview", content_type="image/jpeg")
async def preview(project_id: int) -> AsyncIterator[bytes]: ...


@router.socket("/{project_id}/terminal")
async def terminal(message: Command) -> Output: ...
```

## Protect WebSocket operations

Reuse [the project gates](05-composition.md#access-gates) across
HTTP, binary streams, sockets and WebSocket methods.

```python
router = Router(prefix="/projects", requires=signed_in)


@router.stream("/{project_id}/video", requires=can_manage)
async def video(project_id: int) -> AsyncIterator[bytes]:
    async for frame in frames(project_id):
        yield frame


@router.socket("/{project_id}/live", requires=can_manage)
async def live(socket: Inject[Socket], user: Inject[CurrentUser]) -> None:
    await socket.send(user.name)


projects = WebSocketNamespace("projects")


@projects.method(requires=accessible_project)
async def name(project_id: int, project: Inject[Project]) -> str:
    return project.name


@projects.stream(requires=can_manage)
async def changes(project_id: int) -> AsyncIterator[ProjectEvent]:
    async for event in project_events(project_id):
        yield event


socket = WebSocket("/ws", namespaces=[projects])
router.include_websocket(socket)
```

| Gate on | Runs | Its value lives for |
| --- | --- | --- |
| HTTP or SSE route | Before the handler | One request, including the SSE generator |
| `WebSocket`, its parent router, `@router.socket` or `@router.stream` | Before accepting the WebSocket | One connection |
| `socket.method` | On every call, after parameter validation | One call |
| `socket.stream` | On each open, before issuing a stream ID | One subscription |

Denying a call or subscription leaves the connection open. Long-running handlers
must recheck permissions that can change.

### Write gates that also work for WebSockets

- Inject services with `Inject[T]`. FastAPI's `Depends` only runs for HTTP
  requests and handshakes.
- Take `HTTPConnection` from `starlette.requests` in a shared `@authenticated`
  function.
- Return a value that stays usable after the request scope closes. Canon
  authenticates once per connection and reuses the identity.
- Name the gate's arguments as in the method. Other gates run for every call, so
  each call injects the value for its own arguments.

Declare a gate's errors with `raises=`. A refused handshake answers with
[Problem Details](02-errors.md#what-the-client-receives), like an HTTP route. Keep
native `@router.websocket` handlers on a separate router.

<a id="share-websocket-connection-policy"></a>

## Share WebSocket connection options

Included routers inherit access checks, but each mount has its own transport
settings. Share them with a `WebSocketOptions` dictionary:

```python
from fastapi_canon import WebSocketOptions, WebSocket, WebSocketNamespace
from fastapi_canon.websockets import Limits

shared: WebSocketOptions = {"limits": Limits(), "middleware": [audit]}
projects = WebSocketNamespace("projects")
socket = WebSocket("/session", namespaces=[projects], **shared)
tasks = WebSocketNamespace("tasks")
tasks_socket = WebSocket("/tasks/session", namespaces=[tasks], **shared)
```

A [gate on the mount](integrations/websockets/06-dependencies.md#dishka) prepares a typed
value once per connection. See the [WebSocket guide](04-websockets.md) for limits and errors.

## Typed SSE in the same feature

Add an event stream to the project router.

```python
from fastapi.sse import EventSourceResponse


@router.get("/{project_id}/events", response_class=EventSourceResponse)
async def project_events(project_id: str) -> AsyncIterator[str]:
    yield f"Updated {project_id}"
```

Canon infers the event schema from the return annotation. A stream ends with
`canon.complete`, or with `canon.problem` after a failure. Declare errors with
`raises=` and check access in a [gate](05-composition.md#access-gates), before the
stream starts.

## Success response contracts

`CanonResponse` describes one successful response that FastAPI cannot infer from
the return annotation, such as an empty, binary or custom media-type response:

```python
from fastapi_canon import CanonResponse


@router.delete(
    "/{project_id}",
    raises=[project_not_found],
    response=CanonResponse.empty(),
)
async def delete_project(project_id: str) -> None: ...
```

For a custom media type, supply the schema and headers.

```python
success = CanonResponse(
    media_type="application/example+json",
    schema={"type": "object"},
    description="Example document",
    headers=["X-Request-ID"],
)
```

| Constructor | Default contract |
| --- | --- |
| `CanonResponse.json()` | `application/json` with status 200 |
| `CanonResponse.empty()` | No response content with status 204 |
| `CanonResponse.stream(media_type)` | String stream with status 200 |
| `CanonResponse.binary(media_type)` | Binary string stream with status 200 |

A redirect is an empty response with a 3xx status:

```python
@router.get(
    "/elsewhere",
    response=CanonResponse.empty(status=307),
)
async def elsewhere() -> RedirectResponse: ...
```

`headers=` accepts names or a mapping of OpenAPI header definitions.
`CanonResponse` supplies the status. A conflicting `status_code` or a
`response_model` on an empty response raises `ResponseConfigurationError`.

### Binary and PDF streams

```python
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

from fastapi.responses import StreamingResponse
from fastapi_canon import CanonResponse, Router


router = Router(raises=[AUTHENTICATION_REQUIRED_ERROR, ACCESS_DENIED_ERROR])


def pdf_chunks(path: Path) -> Iterator[bytes]:
    with path.open("rb") as source:
        while chunk := source.read(64 * 1024):
            yield chunk


@router.get(
    "/documents/{document_id}",
    raises=[document_missing],
    response=CanonResponse.binary(
        "application/pdf",
        headers=["Content-Disposition"],
    ),
)
async def document(document_id: UUID) -> StreamingResponse:
    path = Path("documents") / f"{document_id}.pdf"
    if not path.is_file():
        raise DocumentMissing
    return StreamingResponse(
        pdf_chunks(path),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{document_id}.pdf"',
        },
    )
```

Errors still use `application/problem+json`.

## Include a FastAPI router

Wrap generated or third-party `fastapi.APIRouter` instances to declare their errors:

```python
from fastapi import APIRouter
from fastapi_canon import Router

generated_router = APIRouter()


@generated_router.get("/private")
async def private_project() -> dict[str, str]: ...


router = Router(
    include=[generated_router], raises=[project_not_found], http_statuses=[401, 403]
)
```

Every included route then documents and returns these problems.
