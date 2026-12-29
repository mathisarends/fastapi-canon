# WebSocket methods and namespaces

## Define a method

The signature is the contract:

```python
from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import (
    Composition,
    Feature,
    Router,
    WebSocket,
    export_contracts,
    public,
)


class Task(BaseModel):
    id: int
    title: str


tasks = Router(namespace="tasks", requires=public)


@tasks.ws.method()
async def create(title: str, done: bool = False) -> Task:
    return Task(id=1, title=title)


@tasks.ws.method()
async def health() -> None:
    return None


feature = Feature(name="tasks", routers=[tasks])
app = Composition(features=(feature,), websocket=WebSocket(requires=public)).build(
    FastAPI(title="Tasks")
)
contract = export_contracts(
    app, kinds=("openrpc",), base_url="wss://api.example.com"
).openrpc
```

| Parameter | Meaning |
| --- | --- |
| `title: str, done: bool = False` | Named `params`. Unknown names are rejected. |
| `params: ArchiveTask` | One Pydantic model is the whole `params` object |
| `Annotated[int, Path()]` | A path variable of the connection |
| `Inject[T]` | [A service](06-dependency-injection.md), hidden from clients |

Choose another wire name with `name=`:

```python
@tasks.ws.method(name="list", summary="List the current tasks.")
async def list_tasks() -> list[Task]:
    return []
```

## Namespaces

Clients call `tasks.count` and `internal.admin.health` on the same connection:

```python
tasks = Router(namespace="tasks", requires=public)
admin = Router(namespace="internal.admin", requires=public)


@tasks.ws.method()
async def count() -> int:
    return 3


@admin.ws.method()
async def health() -> None:
    return None


feature = Feature(name="tasks", routers=[tasks, admin])
```

### Nested namespaces

A child carries the full name and inherits gates and errors:

```python
admin = Router(namespace="tasks.admin", requires=public)


@admin.ws.method()
async def count() -> int:
    return 3


tasks = Router(namespace="tasks", include=[admin], requires=public)
```

## Connections

| Declaration | Connection |
| --- | --- |
| `Composition(websocket=WebSocket(requires=public))` | A public handshake at `/ws` below `Composition(prefix=...)`. Declare access on each router or call. |
| `Composition(websocket=WebSocket(...))` | The same one, with your path and settings |
| `Router(websocket=WebSocket(...))` | Its own, for this router and the routers it includes |
| `Router(websocket=WebSocket(..., session=True))` | Its own, opened anew for [each client session](#session-connections) |
| `Router(websocket=WebSocket("/{project_id}/ws"))` | Its own, opened by clients with [`connect(project_id=...)`](../06-codegen.md#websocket-connections) |

```python
tasks = Router(namespace="tasks", requires=public)
project = Router(
    prefix="/projects/{project_id}",
    websocket=WebSocket(
        "/ws",
        requires=public,
        name="project",
        subprotocol="ws.v2",
        summary="Project control API.",
    ),
    include=[tasks],
)
```

Canon validates path variables before accepting the connection:

```python
from typing import Annotated

from fastapi import Path


@tasks.ws.method()
async def archive(task_id: int, project_id: Annotated[int, Path()]) -> None: ...
```

## Session connections

Open one connection per [client session](../06-codegen.md#websocket-connections), for example for
a terminal:

```python
terminal = Router(
    namespace="terminal",
    websocket=WebSocket("/terminal", requires=signed_in, session=True),
)
```

## Contract version

```python
composition = Composition(
    features=[Feature(name="tasks", routers=[tasks])],
    websocket=WebSocket(requires=public, version=2),
)
```

## Request deadlines

```python
from fastapi_canon.websockets import Limits

tasks = Router(namespace="tasks", requires=public)


@tasks.ws.method(timeout_seconds=5.0)
async def quick_lookup() -> str:
    return "ready"


@tasks.ws.method(timeout_seconds=None)
async def long_running() -> None:
    await finish_long_running_work()


composition = Composition(
    features=[Feature(name="tasks", routers=[tasks])],
    websocket=WebSocket(requires=public, limits=Limits(request_timeout_seconds=30.0)),
)
```

An expired call answers with `request_timeout`. The deadline includes waiting for a free slot.

## Pending work per connection

`Limits(max_pending_requests=...)` defaults to 1024.

| Over the limit | Result |
| --- | --- |
| Request | Answered with `pending_limit` |
| Notification | Dropped |
| Client keeps flooding | Connection closed with `POLICY_VIOLATION` (1008) |

## Capacity across connections

`Limits` applies to one connection. To bound a whole worker, count in a dependency and a shared
middleware:

```python
import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi_canon import Error
from fastapi_canon.websockets import Middleware, RequestScope


class CapacityReached(Exception):
    pass


capacity_reached = Error(error=CapacityReached, status=503, code="capacity_reached")


class SharedCapacity(Middleware):
    def __init__(self, *, connections: int, requests: int) -> None:
        self.active_connections = 0
        self.active_requests = 0
        self._connection_limit = connections
        self._requests = asyncio.Semaphore(requests)

    async def connection_slot(self) -> AsyncIterator[None]:
        if self.active_connections >= self._connection_limit:
            raise CapacityReached
        self.active_connections += 1
        try:
            yield
        finally:
            self.active_connections -= 1

    @asynccontextmanager
    async def request(self, scope: RequestScope) -> AsyncIterator[None]:
        async with self._requests:
            self.active_requests += 1
            try:
                yield
            finally:
                self.active_requests -= 1
```

```python
from fastapi import Depends
from fastapi_canon import Router, WebSocket

capacity = SharedCapacity(connections=200, requests=64)
tasks = Router(
    namespace="tasks",
    dependencies=[Depends(capacity.connection_slot)],
    raises=[capacity_reached],
    websocket=WebSocket(
        "/ws",
        requires=signed_in,
        middleware=[capacity],
        limits=Limits(max_pending_requests=128),
    ),
)
```

Above the limit, the handshake gets a 503. Put the authentication gate in `requires=` so refused
clients take no slot, and keep HTTP routes on another router.

## Idempotent methods

```python
@tasks.ws.method(idempotent=True)
async def rename(task_id: int, title: str) -> None: ...
```

Clients may [retry](08-clients.md#retry-calls) it after an uncertain delivery.

[Back to documentation](../04-websockets.md)
