# 20. Routers

Import `APIRouter` and `WebSocketChannel` from `fastapi_canon`. One application router
can contribute HTTP calls, typed SSE and JSON-RPC channels:

| Declaration | Endpoint behavior |
| --- | --- |
| `@router.get(...)`, `post(...)`, etc. | HTTP with Canon error/success contracts |
| `@router.get(..., response_class=EventSourceResponse)` | Typed HTTP event stream, terminal problems and completion |
| `router.include_channel(channel, path=...)` | JSON-RPC methods and message streams over one WebSocket |
| `@router.stream(path)` | A binary stream on its own WebSocket; the signature sets the direction |
| `@router.socket(path)` | A typed or raw message socket on its own WebSocket |
| `@router.websocket(...)` | Native FastAPI WebSocket handler and application protocol |

## Include several routers

```python
from app.workspace import changes, files, layout

router = APIRouter(prefix="/workspace", include=[files.router, changes.router])
router.include_routers(layout.router, tags=["workspace"])
```

Children are included in order with the same options. Use separate calls for
different options.

## Typed HTTP options

Your editor completes and checks FastAPI's keyword options, so `summery=` is a
type error. Wrappers can reuse `RouteOptions`, `APIRouteOptions`, `RouterOptions`
and `IncludeRouterOptions` from `fastapi_canon`.

```python
router = APIRouter(namespace="projects", prefix="/v1", redirect_slashes=False)


@router.get("/projects", response_model=list[str], status_code=200)
async def list_projects() -> list[str]:
    return ["canon"]
```

Register all routes before building the application.

## Typed callable endpoints

`Inject[T]` works in functions, callable instances, bound methods,
`functools.partial` and FastAPI dependency functions. Injected values stay out of
the public request schema.

```python
from functools import partial

from dishka import Provider, Scope
from fastapi import FastAPI
from fastapi_canon import APIRouter, Composition, Feature, Inject


class Store:
    async def read(self) -> str:
        return "ok"


class Read:
    async def __call__(self, store: Inject[Store]) -> str:
        return await store.read()


async def read_prefixed(prefix: str, store: Inject[Store]) -> str:
    return prefix + await store.read()


router = APIRouter()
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

from fastapi_canon import APIRouter


router = APIRouter(namespace="projects", prefix="/projects")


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

## Compose channels before choosing their URL

Channels describe operations. The router decides where clients connect. Declare
operations before including the channel, because later ones are not mounted.

```python
from typing import Annotated

from fastapi import FastAPI, Path

from fastapi_canon import APIRouter, Composition, Feature, WebSocketChannel

projects = WebSocketChannel(namespace="projects")
tasks = WebSocketChannel(namespace="tasks")


@projects.method()
async def rename(title: str, project_id: Annotated[int, Path()]) -> str:
    return f"{project_id}: {title}"


@tasks.method()
async def create() -> str:
    return "created"


router = APIRouter(prefix="/projects")
router.include_channels(projects, tasks, path="/{project_id}/session")

app = Composition(features=[Feature(name="projects", routers=[router])]).build(
    FastAPI()
)
```

One connection to `/projects/42/session` provides `projects.rename` and
`tasks.create`:

```json
{"jsonrpc":"2.0","id":1,"method":"projects.rename","params":{"title":"Updated"}}
```

As in FastAPI, the signature is the contract:

- Named parameters form the `params` object; their names are the wire names.
  Defaults make a parameter optional, and unknown names are rejected.
- A single Pydantic model parameter is the whole `params` object.
- `Annotated[T, Path()]` reads a path variable of the mounted URL. Canon validates
  it before accepting the connection and rejects names missing from the path.
- `Inject[T]` resolves dependencies and stays out of the contract.

Separate URLs create separate connections:

```python
router = APIRouter(prefix="/projects")
router.include_channel(projects, path="/{project_id}/session")
router.include_channel(tasks, path="/{project_id}/tasks/session")
```

Each connection has its own limits, pending requests and message streams. Pass
`name=` when a contract needs a stable endpoint name. See
[dependency lifetimes](integrations/websockets/06-dependencies.md).

## Message streams on the same connection

Use `channel.stream()` for JSON messages that keep arriving:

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
HTTP, binary streams, sockets and RPC.

```python
router = APIRouter(prefix="/projects", requires=signed_in)


@router.stream("/{project_id}/video", requires=can_manage)
async def video(project_id: int) -> AsyncIterator[bytes]:
    async for frame in frames(project_id):
        yield frame


@router.socket("/{project_id}/live", requires=can_manage)
async def live(socket: Inject[Socket], user: Inject[CurrentUser]) -> None:
    await socket.send(user.name)


channel = WebSocketChannel(namespace="projects")


@channel.method(requires=can_manage)
async def name(project_id: int, store: Inject[ProjectStore]) -> str:
    project = await store.get(project_id)
    return project.name


@channel.stream(requires=can_manage)
async def changes(project_id: int) -> AsyncIterator[ProjectEvent]:
    async for event in project_events(project_id):
        yield event


router.include_channel(channel, path="/rpc")
```

| Declaration | When Canon checks access |
| --- | --- |
| Router, `socket`, `stream`, `include_channel`, `include_channels` | Before accepting the WebSocket |
| `channel.method` | On every call, after parameter validation |
| `channel.stream` | On each open, before issuing a stream ID |

Denying a call or subscription leaves the connection open. Long-running handlers
must recheck permissions that can change.

### Write gates that also work for RPC

- Inject services with `Inject[T]`. FastAPI's `Depends` only runs for HTTP
  requests and handshakes.
- Take `HTTPConnection` from `starlette.requests` in a shared `@authenticated`
  function.
- Return a value that stays usable after the request scope closes. Canon
  authenticates once per connection and reuses it.
- Without an HTTP connection, pass the identity with
  `channel.create_server(context=user)`.

Declare a gate's errors with `raises=`. A handshake can answer with 401, 403, 404
or 503. Keep native `@router.websocket` handlers on a separate router.

<a id="share-websocket-connection-policy"></a>

## Share WebSocket connection options

Included routers inherit access checks, but each mount has its own transport
settings. Share them with a `ChannelOptions` dictionary:

```python
from fastapi_canon import APIRouter, ChannelOptions
from fastapi_canon.websockets import Limits

router = APIRouter(prefix="/projects", requires=signed_in)
shared: ChannelOptions = {"limits": Limits(), "middleware": [audit]}
router.include_channel(projects, path="/session", **shared)
router.include_channel(tasks, path="/tasks/session", **shared)
```

Use `context=` to prepare a typed value once per connection. Custom handshakes and
resolvers need `CanonWebSocketRouter` from
`fastapi_canon.websockets.adapters.fastapi`. See the
[WebSocket guide](04-websockets.md) for limits and error mappings.

## Typed SSE in the same feature

Add an event stream to the router above.

```python
from fastapi.sse import EventSourceResponse


@router.get(
    "/{project_id}/events",
    response_class=EventSourceResponse,
    operation_id="project_events",
)
async def project_events(project_id: str) -> AsyncIterator[str]:
    yield f"Updated {project_id}"
```

Canon infers the event schema from the return annotation. A stream ends with
`canon.complete`, or with `canon.problem` after a failure. Declare errors with
`raises=` and check access in dependencies, before the stream starts.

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

The generic form accepts a status, media type, OpenAPI schema, description, and
response headers:

```python
success = CanonResponse(
    status=200,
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

Pass `headers=` as a list of names, or as a mapping with full OpenAPI header
definitions. The route uses the contract's status unless you set `status_code`.
Combining an empty response with `response_model` raises
`ResponseConfigurationError`.

### Binary and PDF streams

```python
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

from fastapi.responses import StreamingResponse
from fastapi_canon import APIRouter, CanonResponse


router = APIRouter(raises=[AUTHENTICATION_REQUIRED_ERROR, ACCESS_DENIED_ERROR])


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

## Low-level FastAPI compatibility

Routers that Canon does not create, such as generated or third-party
`fastapi.APIRouter` instances, can still declare contracts through FastAPI's
`responses=` mapping:

```python
from fastapi import APIRouter as FastAPIRouter
from fastapi_canon import CanonResponse
from fastapi_canon.openapi import install_openapi_contracts

generated_router = FastAPIRouter()


@generated_router.get(
    "/private",
    responses=api_errors.responses(
        project_not_found,
        http_statuses=[401, 403],
        success=CanonResponse.json(),
    ),
)
async def private_project() -> dict[str, str]: ...


install_openapi_contracts(app)
```

Call `install_openapi_contracts(app)` yourself only without a `Composition`.
These routes skip the declaration checks of `fastapi_canon.APIRouter`.
