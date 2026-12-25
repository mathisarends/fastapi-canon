# 4. WebSockets

Declare methods and message streams on a router. Each client that connects to `/ws`
can call `tasks.complete` and open `tasks.history` on the same connection.

```python
from collections.abc import AsyncIterator

from fastapi_canon import Feature, Inject, Router

tasks = Router(namespace="tasks", raises=[task_missing])


@tasks.ws.method()
async def complete(task_id: int, service: Inject[TaskService]) -> Task:
    return await service.complete(task_id)


@tasks.ws.stream()
async def history(task_id: int, feed: Inject[TaskEvents]) -> AsyncIterator[TaskUpdated]:
    async for update in feed.watch(task_id):
        yield update


feature = Feature(name="tasks", routers=[tasks], providers=[TaskProvider])
```

`namespace="tasks"` prefixes the operation names. Declare all operations before
creating the feature, and serve them through a [composition](05-composition.md).

## WebSocket calls

Use `ws.method()` for one result. Named parameters form the request, a single
Pydantic model is the whole request and `Inject[T]` resolves services.

```python
task = await client.tasks.complete(task_id=1)
```

## Message streams

Use `ws.stream()` for a finite sequence or live updates. Each call starts a separate
generator. Leaving the block cancels that message stream and leaves the connection open.

```python
async with client.tasks.history(task_id=1) as updates:
    async for update in updates:
        print(update.title)
```

## One connection for the application

The operations of every router share one connection at `/ws`, across features.

```python
projects = Router(namespace="projects")


@projects.ws.method()
async def rename(
    project_id: int, title: str, service: Inject[ProjectService]
) -> Project:
    return await service.rename(project_id, title)
```

Clients can call `tasks.complete`, open `tasks.history` and call `projects.rename`
on one connection. Set its path, limits, handshake gates and errors on the
composition:

```python
from fastapi_canon import Composition, WebSocket
from fastapi_canon.websockets import Limits

composition = Composition(
    prefix="/api",
    features=[tasks_feature, projects_feature],
    websocket=WebSocket("/realtime", requires=signed_in, limits=Limits()),
)
```

Keep `websocket=` off the root router returned by `router_factory`.
Set it on `Composition` or a feature router.

## A connection for one router

Pass `websocket=` to give a router and the routers it includes their own
connection. The path continues the router prefix.

```python
session = Router(
    namespace="session",
    prefix="/projects/{project_id}",
    requires=signed_in,
    websocket=WebSocket("/session", limits=Limits()),
    include=[tasks],
)
```

`/projects/42/session` serves the `session` and `tasks` operations. See
[routers](20-routers.md#give-a-router-its-own-websocket) for path parameters.

## One connection per session

Clients reuse the connections above for all calls. Add `session=True` to a router's
own connection when its server state belongs to one session, such as a terminal:

```python
terminal = Router(
    namespace="terminal",
    websocket=WebSocket("/terminal", session=True),
)
```

Each `api.terminal.connect()` then opens a new connection. See
[session connections](integrations/websockets/01-methods-and-namespaces.md#session-connections).

## Protect operations

Use [`requires=`](20-routers.md#protect-websocket-operations) on the router that
owns the connection for the handshake, and on a child router, method or message
stream for each call or message stream. Router `dependencies=` only run at the
handshake, so a router that joins a connection opened above it must use `requires=`.

In a message stream or a socket that owns its receive loop, use
[`Inject[Scoped[T]]`](09-database.md#short-scopes-for-workers-and-streams)
to keep the verified actor and finish each database transaction before
waiting for another message.

## Read a single raw message

`Socket.receive()` returns a `SocketMessage` (`str` or `bytes`). Handle
`Disconnect` to inspect the close code. For a loop that should simply stop
when the peer disconnects, use `async for message in socket`.

```python
import logging

from fastapi_canon import Inject, Router
from fastapi_canon.websockets import Disconnect, Socket, SocketMessage

messages = Router()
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

## Which one?

A declaration with a path owns its endpoint: `@router.get`, `@router.socket(path)`,
`@router.stream(path)`. `router.ws.*` takes no path and declares an operation on the shared
connection.

| Need | Use | Guide |
| --- | --- | --- |
| One result per call | `@tasks.ws.method()` | [Methods](integrations/websockets/01-methods-and-namespaces.md) |
| Finite or live JSON updates | `@tasks.ws.stream()` | [Message streams](integrations/websockets/02-message-streams.md) |
| Binary download, upload or duplex | `@router.stream(path)` | [Binary streams](integrations/websockets/04-binary-streams.md) |
| Independent send and receive loops | `@router.socket(path)` | [Sockets](integrations/websockets/05-sockets.md) |

## Go deeper

[Dependency injection](integrations/websockets/06-dependency-injection.md) ·
[errors](integrations/websockets/07-errors.md) ·
[clients](integrations/websockets/08-clients.md) ·
[telemetry](integrations/websockets/09-observability.md) ·
[production checklist](integrations/websockets/10-production-checklist.md) ·
[migration](integrations/websockets/11-migration.md) ·
[wire protocol](integrations/websockets/12-protocol.md) ·
[deployment and testing](integrations/websockets/13-deployment-and-testing.md)

---

Previous: [3. Streaming](03-streaming.md) · [Learning path](README.md) · Next: [5. Composition](05-composition.md)
