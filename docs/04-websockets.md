# 4. WebSockets

Declare the path once. Each client that connects to `/ws` can call
`tasks.complete` and open `tasks.history` on the same connection.

```python
from collections.abc import AsyncIterator

from fastapi_canon import Feature, Inject, WebSocket, WebSocketNamespace

tasks = WebSocketNamespace("tasks")


@tasks.method(raises=[task_missing])
async def complete(task_id: int, service: Inject[TaskService]) -> Task:
    return await service.complete(task_id)


@tasks.stream()
async def history(task_id: int, feed: Inject[TaskEvents]) -> AsyncIterator[TaskUpdated]:
    async for update in feed.watch(task_id):
        yield update


socket = WebSocket("/ws", namespaces=[tasks])
feature = Feature(name="tasks", sockets=[socket], providers=[TaskProvider])
```

`WebSocketNamespace("tasks")` holds the handlers and prefixes their names.
`WebSocket` declares the server endpoint. Every client opens its own connection.

## WebSocket calls

Use `method()` for one result. Named parameters form the request, a single
Pydantic model is the whole request and `Inject[T]` resolves services.

```python
task = await client.tasks.complete(task_id=1)
```

## Streams

Use `stream()` for a finite sequence or live updates. Each call starts a separate
generator. Leaving the block cancels that stream and leaves the socket open.

```python
async with client.tasks.history(task_id=1) as updates:
    async for update in updates:
        print(update.title)
```

## Share a socket across namespaces

Declare another namespace, in the same or another module, and list both on the socket.

```python
projects = WebSocketNamespace("projects")


@projects.method()
async def rename(
    project_id: int, title: str, service: Inject[ProjectService]
) -> Project:
    return await service.rename(project_id, title)


socket = WebSocket("/ws", namespaces=[tasks, projects])
```

Clients can call `tasks.complete`, open `tasks.history` and call `projects.rename`
on one connection to `/ws`. All three share authentication and connection limits.

For separate paths, declare two `WebSocket` objects and pass both to `sockets=`.

## Register the socket

Declare all handlers before creating the feature. To share a router prefix
or its access gates, use [`router.include_websocket(socket)`](20-routers.md#mount-a-websocket-on-a-router)
and register just the router with the feature.

Use [`requires=`](20-routers.md#protect-websocket-operations) on the socket
for the handshake and on a method or stream for each call or subscription.
In a stream or a socket that owns its receive loop, use
[`Inject[Scoped[T]]`](09-database.md#short-scopes-for-workers-and-streams)
to keep the verified actor and finish each database transaction before
waiting for another message.

## Which one?

| Need | Use | Guide |
| --- | --- | --- |
| One result per call | `@tasks.method()` | [Methods](integrations/websockets/01-services.md) |
| Finite or live JSON updates | `@tasks.stream()` | [Message streams](integrations/websockets/02-message-streams.md) |
| Binary download, upload or duplex | `@router.stream(path)` | [Binary streams](integrations/websockets/04-streams.md) |
| Independent send and receive loops | `@router.socket(path)` | [Sockets](integrations/websockets/05-sockets.md) |

## Go deeper

[Authentication](integrations/websockets/06-dependencies.md) ·
[errors](integrations/websockets/07-errors.md) ·
[clients](integrations/websockets/08-clients.md) ·
[telemetry](integrations/websockets/09-observability.md) ·
[hardening](integrations/websockets/10-hardening-overview.md) ·
[migration](integrations/websockets/11-migration.md) ·
[wire protocol](integrations/websockets/12-protocol.md) ·
[deployment and testing](integrations/websockets/13-transports.md)

---

Previous: [3. Streaming](03-streaming.md) · [Learning path](README.md) · Next: [5. Composition](05-composition.md)
