# 4. WebSockets

Declare methods and message streams on a router. All routers share one connection at `/ws`.

```python
from collections.abc import AsyncIterator

from fastapi_canon import Composition, Feature, Inject, Router, WebSocket, public

tasks = Router(namespace="tasks", requires=public, raises=[task_missing])


@tasks.ws.method()
async def complete(task_id: int, service: Inject[TaskService]) -> Task:
    return await service.complete(task_id)


@tasks.ws.stream()
async def history(task_id: int, feed: Inject[TaskEvents]) -> AsyncIterator[TaskUpdated]:
    async for update in feed.watch(task_id):
        yield update


feature = Feature(name="tasks", routers=[tasks], providers=[TaskProvider])
composition = Composition(features=[feature], websocket=WebSocket(requires=public))
```

Generated clients call them like functions:

```python
task = await client.tasks.complete(task_id=1)
```

```python
async with client.tasks.history(task_id=1) as updates:
    async for update in updates:
        print(update.title)
```

Leaving the block cancels the message stream and keeps the connection open.

## Which one?

| Need | Use | Guide |
| --- | --- | --- |
| One result per call | `@tasks.ws.method()` | [Methods](websockets/01-methods-and-namespaces.md) |
| Finite or live JSON updates | `@tasks.ws.stream()` | [Message streams](websockets/02-message-streams.md) |
| Binary download, upload or duplex | `@router.stream(path)` | [Binary streams](websockets/04-binary-streams.md) |
| Independent send and receive loops | `@router.socket(path)` | [Sockets](websockets/05-sockets.md) |

## One connection for the application

Set the path, limits and handshake gates on the composition:

```python
from fastapi_canon import Composition, WebSocket
from fastapi_canon.websockets import Limits

composition = Composition(
    prefix="/api",
    features=[tasks_feature, projects_feature],
    websocket=WebSocket("/realtime", requires=signed_in, limits=Limits()),
)
```

## A connection for one router

```python
session = Router(
    namespace="session",
    prefix="/projects/{project_id}",
    requires=signed_in,
    websocket=WebSocket("/session", limits=Limits()),
    include=[tasks],
)
```

`/projects/42/session` serves the `session` and `tasks` operations.

## One connection per session

Use `session=True` when the server state belongs to one session, such as a terminal. Each
`api.terminal.connect()` then opens a new connection.

```python
terminal = Router(
    namespace="terminal",
    websocket=WebSocket("/terminal", requires=signed_in, session=True),
)
```

## Protect operations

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

| Gate on | Runs |
| --- | --- |
| The router that owns the connection | Once, at the handshake |
| A router that joins a connection, or an operation | On each call or stream |

Use [`Inject[Scoped[T]]`](09-database.md#short-scopes-for-workers-and-streams) for database work
in a message stream or socket loop.

## Read a single raw message

```python
import logging

from fastapi_canon import Inject, Router, public
from fastapi_canon.websockets import Disconnect, Socket, SocketMessage

messages = Router(requires=public)
logger = logging.getLogger(__name__)


@messages.socket("/echo")
async def echo(socket: Inject[Socket]) -> None:
    try:
        message: SocketMessage = await socket.receive()
    except Disconnect as closed:
        logger.info("Peer disconnected with %s", closed.code)
        return
    await socket.send(message)
```

Use `async for message in socket` for a loop that stops when the peer disconnects.

## Go deeper

[Dependency injection](websockets/06-dependency-injection.md) ·
[errors](websockets/07-errors.md) ·
[clients](websockets/08-clients.md) ·
[telemetry](websockets/09-observability.md) ·
[production checklist](websockets/10-production-checklist.md) ·
[wire protocol](websockets/12-protocol.md) ·
[deployment and testing](websockets/13-deployment-and-testing.md)

---

Previous: [3. Streaming](03-streaming.md) · [Docs](README.md) · Next: [5. Composition](05-composition.md)
