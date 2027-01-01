# 20. Routers

| Declaration | Endpoint behavior |
| --- | --- |
| `@router.get(...)`, `post(...)`, etc. | HTTP with Canon error/success contracts |
| `@router.sse.get(...)`, `@router.sse.post(...)` | Typed HTTP event stream, terminal problems and completion |
| `@router.ws.method()`, `@router.ws.stream()` | JSON-RPC methods and message streams over one WebSocket |
| `@router.stream(path)` | A binary stream on its own WebSocket; the signature sets the direction |
| `@router.socket(path)` | A typed or raw message socket on its own WebSocket |
| `@router.webrtc(path)` | [WebRTC session](11-webrtc.md) |
| `@router.websocket(...)` | Native FastAPI WebSocket |
| `@mcp.tool()`, `@mcp.resource(uri)`, `@mcp.prompt()` | [MCP](12-mcp.md) operations on `mcp = router.mcp` |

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

Children inherit prefix, namespace, tags, gates and errors. Register only the parent.

## Include a FastAPI router

Declare errors for generated or third-party routers:

```python
from fastapi import APIRouter

generated_router = APIRouter()


@generated_router.get("/private")
async def private_project() -> dict[str, str]: ...


router = Router(
    include=[generated_router], raises=[project_not_found], http_statuses=[401, 403]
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
projects = Router(namespace="projects")
mcp = projects.mcp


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
| `@mcp.tool()` on `get` | `projects_get` |

An included router adds its namespace to the parent's:

```python
members = Router(namespace="members")
settings = Router()
projects = Router(namespace="projects", include=[members, settings])
```

| Operation on | Public name |
| --- | --- |
| `members` | `projects.members.get` |
| `settings` | `projects.get` |
| `members` with `operation_id="team.get"` | `team.get` |

## Protect WebSocket operations

See the [example](04-websockets.md#protect-operations).

| Gate on | Runs | Its value lives for |
| --- | --- | --- |
| HTTP or SSE route | Before the handler | One request, including the SSE generator |
| `WebSocket`, the router that declares it, its parents, `@router.socket(path)` or `@router.stream(path)` | Before accepting the WebSocket | One connection |
| A router that joins a parent's or the application's connection | With each call or message stream | One call or message stream |
| `ws.method` | On every call, after parameter validation | One call |
| `ws.stream` | On each open, before issuing a stream ID | One message stream |

- Use `requires=`, not `dependencies=`, on a router that joins a connection.
- Recheck permissions that can change in long-running handlers.
- Inject services with `Inject[T]`. `Depends` fails in WebSocket handlers.

## Typed callable endpoints

`Inject[T]` also works in callable instances, bound methods and `partial`:

```python
from functools import partial


async def read_prefixed(prefix: str, store: Inject[Store]) -> str:
    return prefix + await store.read()


router.get("/cached", operation_id="store.cached")(partial(read_prefixed, "cached:"))
```

A custom `route_class` replaces Canon's injection.

## Success response contracts

Describe a response that the return annotation cannot express:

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
