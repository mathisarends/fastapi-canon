# 20. Routers

Group routes with `Router` and `WebSocket` from `fastapi_canon`.

| Declaration | Endpoint behavior |
| --- | --- |
| `@router.get(...)`, `post(...)`, etc. | HTTP with Canon error/success contracts |
| `@router.get(..., response_class=EventSourceResponse)` | Typed HTTP event stream, terminal problems and completion |
| `@router.ws.method()`, `@router.ws.stream()` | JSON-RPC methods and message streams over one WebSocket |
| `@router.stream(path)` | A binary stream on its own WebSocket; the signature sets the direction |
| `@router.socket(path)` | A typed or raw message socket on its own WebSocket |
| `@router.webrtc(path)` | [WebRTC session](11-webrtc.md) |
| `@router.websocket(...)` | Native FastAPI WebSocket handler and application protocol |
| `@router.mcp.tool()`, `@router.mcp.resource(uri)`, `@router.mcp.prompt()` | [MCP](12-mcp.md) operations |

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

Register only the parent. Children inherit prefix, tags, gates and errors.
Pass children in route order. Put operation-specific errors on the decorator.

## Typed HTTP options

Forward keyword arguments with `RouterKwargs`, `RouteKwargs`, `APIRouteKwargs`
or `IncludeRouterKwargs` from `fastapi_canon`. Pass `*Options` objects such as
`ErrorOptions` as one value.

```python
from typing import Unpack

from fastapi_canon import Router, RouterKwargs


def routes(**kwargs: Unpack[RouterKwargs]) -> Router:
    return Router(**kwargs)


router = routes(namespace="projects", prefix="/v1", requires=signed_in)
```

Pass `path` and the child router separately. Set `response_model` to override the
return annotation and `status_code=201` for Created.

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
- The [dependency check](23-checks-and-diagnostics.md#http-and-sse-endpoint-dependency-checks)
  reports missing bindings before startup.

## Operation names

Call decorators with parentheses. Set `Router(namespace=...)` once. The default
local name is the function name. On Canon decorators, `name=` replaces the
local name. On HTTP and SSE routes, `operation_id=` sets the entire ID.

```python
projects = Router(namespace="projects")


@projects.get("/{project_id}")
async def get(project_id: int) -> int:
    return project_id


@projects.ws.method(name="complete")
async def finish() -> None: ...
```

| Declaration | Public name |
| --- | --- |
| HTTP above | `projects.get` |
| WebSocket above | `projects.complete` |
| `@projects.webrtc("/live", name="video")` | `projects.video` |
| `@projects.socket("/chat", name="talk")` | `projects.talk` |
| `@projects.stream("/preview", name="frames")` | `projects.frames` |
| `@router.mcp.tool()` on `get_portfolio` in `portfolio` | `portfolio_get_portfolio` |
| `@router.mcp.resource("portfolio://{id}")` in `portfolio` | `portfolio://portfolio/{id}` |

MCP joins names with underscores. Included routers keep their own namespace.
Without one, use the local name. Prefixes, tags and feature names leave IDs
unchanged. A custom `generate_unique_id_function=` replaces HTTP ID generation.
Check duplicates with `fastapi-canon check composition --composition app:composition`.

## Give a router its own WebSocket

[WebSocket operations](04-websockets.md) share the connection at `/ws`. Pass
`websocket=` to serve a router and the routers it includes on their own
connection.

```python
from typing import Annotated

from fastapi import FastAPI, Path

from fastapi_canon import Composition, Feature, Router, WebSocket

tasks = Router(namespace="tasks")


@tasks.ws.method()
async def create() -> str:
    return "created"


projects = Router(
    namespace="projects",
    prefix="/projects",
    websocket=WebSocket("/{project_id}/session"),
    include=[tasks],
)


@projects.ws.method()
async def rename(title: str, project_id: Annotated[int, Path()]) -> str:
    return f"{project_id}: {title}"


app = Composition(features=[Feature(name="projects", routers=[projects])]).build(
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
[WebSocket parameter rules](integrations/websockets/01-methods-and-namespaces.md#define-a-method).

- An included router without `websocket=` joins its nearest parent's connection.
- For a second path, declare `websocket=` on another router.
- `WebSocket(name=...)` names the connection.
- Add [`session=True`](integrations/websockets/01-methods-and-namespaces.md#session-connections)
  for one connection per session.

See [dependency lifetimes](integrations/websockets/06-dependency-injection.md).

## Message streams on the same connection

Declare message streams with `@router.ws.stream()`.

```python
@projects.ws.stream(name="events")
async def project_events() -> AsyncIterator[str]:
    yield "updated"
```

Cancelling one message stream leaves other operations available. Declare
binary transfers and sockets on the router, each with its own path:

```python
@projects.stream("/{project_id}/preview", media_type="image/jpeg")
async def preview(project_id: int) -> AsyncIterator[bytes]: ...


@projects.socket("/{project_id}/terminal")
async def terminal(message: Command) -> Output: ...
```

## Protect WebSocket operations

Reuse [the project gates](05-composition.md#access-gates) across
HTTP, binary streams, sockets and WebSocket methods.

```python
router = Router(
    namespace="projects",
    prefix="/projects",
    requires=signed_in,
    websocket=WebSocket("/ws"),
)


@router.stream("/{project_id}/video", requires=can_manage)
async def video(project_id: int) -> AsyncIterator[bytes]:
    async for frame in frames(project_id):
        yield frame


@router.socket("/{project_id}/live", requires=can_manage)
async def live(socket: Inject[Socket], user: Inject[CurrentUser]) -> None:
    await socket.send(user.name)


@router.ws.method(requires=accessible_project)
async def name(project_id: int, project: Inject[Project]) -> str:
    return project.name


@router.ws.stream(requires=can_manage)
async def changes(project_id: int) -> AsyncIterator[ProjectEvent]:
    async for event in project_events(project_id):
        yield event
```

| Gate on | Runs | Its value lives for |
| --- | --- | --- |
| HTTP or SSE route | Before the handler | One request, including the SSE generator |
| `WebSocket`, the router that declares it, its parents, `@router.socket(path)` or `@router.stream(path)` | Before accepting the WebSocket | One connection |
| A router that joins a parent's or the application's connection | With each call or message stream | One call or message stream |
| `ws.method` | On every call, after parameter validation | One call |
| `ws.stream` | On each open, before issuing a stream ID | One message stream |

Denying either leaves the connection open. Long-running handlers must recheck
permissions that can change.

Canon rejects `dependencies=` on a router that joins such a connection. Use
`requires=`.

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

## Share WebSocket connection options

Use `SocketRouteKwargs` for `router.socket` and `StreamRouteKwargs` for
`router.stream`. Only `WebSocket` accepts `session=` via `WebSocketKwargs`.

```python
from fastapi_canon import Router, WebSocket, WebSocketKwargs
from fastapi_canon.websockets import Limits

shared: WebSocketKwargs = {"limits": Limits(), "middleware": [audit]}
projects = Router(namespace="projects", websocket=WebSocket("/session", **shared))
tasks = Router(namespace="tasks", websocket=WebSocket("/tasks/session", **shared))
```

A [gate on the connection](integrations/websockets/06-dependency-injection.md#dishka) prepares a typed
value once per connection. The [WebSocket guide](04-websockets.md) covers limits and errors.

## Typed SSE in the same feature

Add an event stream to the router.

```python
from fastapi.sse import EventSourceResponse


@router.get("/{project_id}/events", response_class=EventSourceResponse)
async def project_events(project_id: str) -> AsyncIterator[str]:
    yield f"Updated {project_id}"
```

Canon infers the event schema from the return annotation. The event stream ends with
`canon.complete`, or with `canon.problem` after a failure. Declare errors with
`raises=` and check access in a [gate](05-composition.md#access-gates), before it
starts.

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
| `CanonResponse.stream(media_type)` | Streamed text with status 200 |
| `CanonResponse.binary(media_type)` | Binary body with status 200 |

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

### Binary and PDF responses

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

Errors use `application/problem+json`.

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

Every included route documents and returns these problems.
