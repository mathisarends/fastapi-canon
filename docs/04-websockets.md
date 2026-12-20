# 4. WebSockets

Use one WebSocket for calls and JSON streams. Install
`fastapi-canon[websockets]` 0.37.0 or later.

## RPC calls

Use `method()` when the client asks for one result.

```python
from collections.abc import AsyncIterator

from fastapi_canon import APIRouter, Inject
from fastapi_canon.integrations.websockets import WebSocketChannel

tasks = WebSocketChannel(namespace="tasks")


@tasks.method(raises=[task_missing])
async def complete(task_id: int, service: Inject[TaskService]) -> Task:
    return await service.complete(task_id)
```

Parameters work like FastAPI: named parameters form the request, a single
Pydantic model is the whole request, `Inject[T]` resolves services. The client
calls `tasks.complete`:

```python
task = await client.tasks.complete(task_id=1)
```

Canon handles request IDs, correlation, timeouts and typed errors.

## Streams

Use `stream()` when the client chooses when to start receiving updates.
One call can return a task's history or keep sending live changes indefinitely.
Each call starts a separate generator that the client can cancel independently.

```python
@tasks.stream()
async def history(
    task_id: int, events: Inject[TaskEvents]
) -> AsyncIterator[TaskUpdated]:
    async for update in events.history(task_id):
        yield update
```

```python
async with client.tasks.history(task_id=1) as updates:
    async for update in updates:
        print(update.title)
```

For live updates, open a parameterless stream once when the app starts.
If several views need the same data, share the results in the app.

## Mount the channel

Register all handlers before mounting. The router captures the declarations
at that point.

```python
router = APIRouter()
router.include_channel(tasks, path="/ws")
```

Unreleased. Use [`requires=`](20-routers.md#protect-websocket-operations) on the
router for the handshake and on a method or stream for each call or subscription.
Inject a request-scoped service directly for a method. For long streams, use
[short scopes](09-database.md#short-scopes-for-workers-and-streams) to keep the
verified actor across transactions.

## Which one?

| Need | Use | Guide |
| --- | --- | --- |
| One result per call | `@channel.method()` | [Methods](integrations/websockets/01-services.md) |
| Finite or live JSON updates | `@channel.stream()` | [Message streams](integrations/websockets/02-message-streams.md) |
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
[transport adapters](integrations/websockets/13-transports.md)

---

Previous: [3. Streaming](03-streaming.md) · [Learning path](README.md) · Next: [5. Composition](05-composition.md)
