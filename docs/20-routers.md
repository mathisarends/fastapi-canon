# 20. Routers

| Declaration | Endpoint behavior |
| --- | --- |
| `@router.get(...)`, `post(...)`, etc. | HTTP with Canon error/success contracts |
| `@router.get(..., response_class=EventSourceResponse)` | Typed HTTP event stream, terminal problems and completion |
| `@router.ws.method()`, `@router.ws.stream()` | JSON-RPC methods and message streams over one WebSocket |
| `@router.stream(path)` | A binary stream on its own WebSocket; the signature sets the direction |
| `@router.socket(path)` | A typed or raw message socket on its own WebSocket |
| `@router.webrtc(path)` | [WebRTC session](11-webrtc.md) |
| `@router.websocket(...)` | Native FastAPI WebSocket |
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

Register the parent. Children inherit prefix, tags, gates and errors.

## Include a FastAPI router

Declare errors for generated or third-party routers:

```python
from fastapi import APIRouter

generated_router = APIRouter()


@generated_router.get("/private")
async def private_project() -> dict[str, str]: ...


router = Router(
    include=[generated_router],
    requires=public,
    raises=[project_not_found],
    http_statuses=[401, 403],
)
```

## HTTP idempotence

```python
@router.put("/{task_id}", idempotent=True)
async def rename(task_id: int, title: str) -> Task: ...
```

Make repeated requests safe. OpenAPI exports
`x-canon-idempotent: true` for [client retries](06-codegen.md#http-retries).

## Operation names

```python
projects = Router(namespace="projects", requires=public)


@projects.get("/{project_id}")
async def get(project_id: int) -> int:
    return project_id


@projects.get("/", name="list", summary="List Projects")
async def list_projects() -> list[int]: ...


@projects.ws.method(name="complete")
async def finish() -> None: ...
```

Public names join the namespace with `name=` or the function name. On HTTP and SSE,
`operation_id=` sets the whole name. Use `summary=` to override the OpenAPI
summary derived from `name=`.

| Declaration | Public name |
| --- | --- |
| `@projects.get(...)` on `get` | `projects.get` |
| `@projects.get("/", name="list")` | `projects.list` |
| `@projects.ws.method(name="complete")` | `projects.complete` |
| `@projects.webrtc("/live", name="video")` | `projects.video` |
| `@projects.socket("/chat", name="talk")` | `projects.talk` |
| `@projects.stream("/preview", name="frames")` | `projects.frames` |
| `@projects.mcp.tool()` on `get` | `projects_get` |

## Give a router its own WebSocket

```python
from typing import Annotated

from fastapi import FastAPI, Path

from fastapi_canon import Composition, Feature, Router, WebSocket, public

tasks = Router(namespace="tasks", requires=public)


@tasks.ws.method()
async def create() -> str:
    return "created"


projects = Router(
    namespace="projects",
    prefix="/projects",
    websocket=WebSocket("/{project_id}/session", requires=public),
    include=[tasks],
)


@projects.ws.method(requires=public)
async def rename(title: str, project_id: Annotated[int, Path()]) -> str:
    return f"{project_id}: {title}"


app = Composition(features=[Feature(name="projects", routers=[projects])]).build(
    FastAPI()
)
```

Call both on `/projects/42/session`:

```json
{"jsonrpc":"2.0","id":1,"method":"projects.rename","params":{"title":"Updated"}}
```

[Generated clients](06-codegen.md#websocket-connections) open one connection per project:

```python
async with api.projects.connect(project_id=42) as project:
    await project.rename(title="Updated")
```

```ts
await using project = await api.projects.connect({ projectId: 42 });
await project.rename({ title: "Updated" });
```

Included routers join the nearest parent's connection: `api.tasks.connect(project_id=42)`.

This gate guards the handshake, not the HTTP routes:

```python
live = Router(
    websocket=WebSocket("/live", requires=trusted_origin),
    include=[home.router, preview.router],
)
```

## Protect WebSocket operations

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

- Set `requires=` separately for handshakes and calls.
- Recheck permissions that can change in long-running handlers.
- Inject services with `Inject[T]`. `Depends` only runs for HTTP and handshakes.

## Share WebSocket connection options

```python
from fastapi_canon.websockets import Limits


def connection(path: str) -> WebSocket:
    return WebSocket(path, requires=signed_in, limits=Limits(), middleware=[audit])


projects = Router(namespace="projects", websocket=connection("/session"))
tasks = Router(namespace="tasks", websocket=connection("/tasks/session"))
```

## Typed callable endpoints

`Inject[T]` also works in callable instances, bound methods and `partial`:

```python
from functools import partial

from dishka import Provider, Scope
from fastapi import FastAPI
from fastapi_canon import Composition, Feature, Inject, Router, public


class Store:
    async def read(self) -> str:
        return "ok"


class Read:
    async def __call__(self, store: Inject[Store]) -> str:
        return await store.read()


async def read_prefixed(prefix: str, store: Inject[Store]) -> str:
    return prefix + await store.read()


router = Router(requires=public)
router.get("/read", operation_id="store.read")(Read())
router.get("/cached", operation_id="store.cached")(partial(read_prefixed, "cached:"))
bindings = Provider()
bindings.provide(Store, scope=Scope.REQUEST)
app = Composition(
    features=[Feature(name="store", routers=[router], providers=[bindings])]
).build(FastAPI())
```

A custom `route_class` replaces Canon's injection.

## Success response contracts

Use an explicit response when needed.

```python
from fastapi_canon import CanonResponse


@router.delete(
    "/{project_id}",
    raises=[project_not_found],
    response=CanonResponse.empty(),
)
async def delete_project(project_id: str) -> None: ...
```

```python
success = CanonResponse(
    media_type="application/example+json",
    schema={"type": "object"},
    description="Example document",
    headers=["X-Request-ID"],
)
```

| Constructor | Default contract and status |
| --- | --- |
| `CanonResponse.json()` | `application/json`, 200 |
| `CanonResponse.empty()` | No response content, 204 |
| `CanonResponse.stream(media_type)` | Streamed text, 200 |
| `CanonResponse.binary(media_type)` | Binary body, 200 |

A redirect is an empty response with a 3xx status:

```python
@router.get("/elsewhere", response=CanonResponse.empty(status=307))
async def elsewhere() -> RedirectResponse: ...
```

See also [downloads](08-file-transfers.md#downloads).
