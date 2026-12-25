# WebSocket methods and namespaces

Declare methods and message streams on a `Router`. Its `namespace=` prefixes their names,
and a `Feature` serves them.

## Define a method

Methods are async free functions. As in FastAPI, the signature is the contract:

- Named parameters form the `params` object. Defaults make them optional, and
  unknown names are rejected.
- A single Pydantic model parameter is the whole `params` object.
- `Annotated[T, Path()]` reads a path variable; see [connections](#connections).
- `Inject[T]` parameters are dependencies; see [dependency injection](06-dependency-injection.md).

The return annotation describes the result.

```python
from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import Composition, Feature, Router, export_contracts


class Task(BaseModel):
    id: int
    title: str


tasks = Router(namespace="tasks")


@tasks.ws.method()
async def create(title: str, done: bool = False) -> Task:
    return Task(id=1, title=title)


@tasks.ws.method()
async def health() -> None:
    return None


feature = Feature(name="tasks", routers=[tasks])
app = Composition(features=(feature,)).build(FastAPI(title="Tasks"))
contract = export_contracts(
    app, kinds=("openrpc",), base_url="wss://api.example.com"
).openrpc
```

The methods are exposed as `tasks.create` and `tasks.health` on `/ws`. Use an
explicit decorator name when the Python and wire names should differ:

```python
@tasks.ws.method(name="list", summary="List the current tasks.")
async def list_tasks() -> list[Task]:
    return []
```

If `summary` is omitted, the first line of the function docstring becomes the
contract summary.

## Namespaces

`Router(namespace=...)` prefixes the names of the router's operations. Routers
without `websocket=` share one connection:

```python
tasks = Router(namespace="tasks")
admin = Router(namespace="internal.admin")


@tasks.ws.method()
async def count() -> int:
    return 3


@admin.ws.method()
async def health() -> None:
    return None


feature = Feature(name="tasks", routers=[tasks, admin])
```

The client can call `tasks.count` and `internal.admin.health` on `/ws`.
Names must be unique within a connection. An operation cannot also be the
prefix of another one. A router without `namespace=` declares unprefixed operations.

### Nested namespaces

Give a child router the full name and include it in its parent. It inherits the
parent's gates and [errors](07-errors.md#share-errors):

```python
admin = Router(namespace="tasks.admin")


@admin.ws.method()
async def count() -> int:
    return 3


tasks = Router(namespace="tasks", include=[admin])
```

Clients call `tasks.admin.count`. Register only the parent with the feature. For a
single nested operation, put the dot in its name:

```python
@tasks.ws.method(name="settings.update")
async def update_settings() -> None: ...  # tasks.settings.update
```

## Connections

Declare every operation before you create the `Feature`.
[Inspect the connections](../../23-checks-and-diagnostics.md#inspect-websocket-connections)
if a method is missing.

| Declaration | Connection |
| --- | --- |
| No `websocket=` | One that all routers share, at `/ws` below `Composition(prefix=...)` |
| `Composition(websocket=WebSocket(...))` | The same one, with your path and settings |
| `Router(websocket=WebSocket(...))` | Its own, for this router and the routers it includes |
| `Router(websocket=WebSocket(..., session=True))` | Its own, opened anew for [each client session](#session-connections) |

A router's path continues its prefix. Set the connection name, subprotocol
and summary on the `WebSocket`. A [gate](06-dependency-injection.md#dishka) in `requires=`
can supply a value once per connection.

```python
tasks = Router(namespace="tasks")
project = Router(
    prefix="/projects/{project_id}",
    websocket=WebSocket(
        "/ws",
        name="project",
        subprotocol="ws.v2",
        summary="Project control API.",
    ),
    include=[tasks],
)
```

Read path variables with `Path()`. Canon validates them before accepting the
connection. Use `Path(alias="projectId")` when the names differ.

```python
from typing import Annotated

from fastapi import Path


@tasks.ws.method()
async def archive(task_id: int, project_id: Annotated[int, Path()]) -> None: ...
```

## Session connections

Add `session=True` to a router's own connection when the server state lives as long
as the connection, such as a terminal. The client then opens one connection per session:

```python
terminal = Router(
    namespace="terminal",
    websocket=WebSocket("/terminal", session=True),
)
```

The router needs a namespace. Name the routers it includes `terminal.<name>`.

The [`app-sdk`](../../06-codegen.md#websocket-connections) offers these operations only
on a session from `api.terminal.connect()`. With the standalone clients, open a
separate client for each session.

## Contract version

Set the version once on the composition when you change the wire contract. Sockets,
binary streams and router-owned connections use it and it appears as `2.0.0` in OpenRPC:

```python
composition = Composition(
    features=[Feature(name="tasks", routers=[tasks])],
    websocket=WebSocket(version=2),
)
```

## Request deadlines

Requests run without a limit by default. Set one for the connection and override
it per method. `None` disables it:

```python
from fastapi_canon.websockets import Limits

tasks = Router(namespace="tasks")


@tasks.ws.method(timeout_seconds=5.0)
async def quick_lookup() -> str:
    return "ready"


@tasks.ws.method(timeout_seconds=None)
async def long_running() -> None:
    await finish_long_running_work()


composition = Composition(
    features=[Feature(name="tasks", routers=[tasks])],
    websocket=WebSocket(limits=Limits(request_timeout_seconds=30.0)),
)
```

The deadline includes waiting for a free slot, middleware and dependencies. On
expiry, Canon cancels the method and answers with `request_timeout` (`-32000`).

- Let `asyncio.CancelledError` propagate. Blocking CPU work cannot be interrupted.
- For message streams, the deadline covers only opening and cancelling.
- Clients can also [cancel a request](12-protocol.md#request-cancellation).

## Pending work per connection

`Limits(max_pending_requests=...)` bounds the requests that run or wait on one
connection. The default is 1024. Each item of a batch counts.

| Over the limit | Result |
| --- | --- |
| Request | Answered with `pending_limit` |
| Notification | Dropped |
| Client keeps flooding | Connection closed with `POLICY_VIOLATION` (1008) |

## Capacity across connections

`Limits` applies to one connection. To bound a whole worker, count its connections
in a dependency with `yield` and its requests in one shared middleware instance:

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

Take the slot on the router that owns the connection and declare its error there:

```python
from fastapi import Depends
from fastapi_canon import Router, WebSocket

capacity = SharedCapacity(connections=200, requests=64)
tasks = Router(
    namespace="tasks",
    dependencies=[Depends(capacity.connection_slot)],
    raises=[capacity_reached],
    websocket=WebSocket(
        "/ws", middleware=[capacity], limits=Limits(max_pending_requests=128)
    ),
)
```

The slot stays taken until the connection ends. Above the limit, Canon answers the
handshake with status 503. Each worker process counts separately. The request limit
only counts method calls.

- Put the [authentication gate](../../20-routers.md#protect-websocket-operations) in
  `requires=` on the same router. Refused clients then take no slot.
- Keep HTTP routes on another router, because every route on this one takes a slot.

## Idempotent methods

Declare `@tasks.ws.method(idempotent=True)` when running a method twice has the same
effect as running it once. Clients may then [retry](08-clients.md#retry-calls) it
after an uncertain delivery. Canon does not deduplicate requests.

## Pydantic models

Field names are sent as written, so `project_id` stays `project_id`. For camelCase,
give your models a shared base with `alias_generator=to_camel` and regenerate the
clients. See [shared DTOs](../../06-codegen.md).

Named parameters have no alias generator. Take a single params model to accept
`projectId`:

```python
@tasks.ws.method()
async def archive(params: ArchiveTask) -> None: ...
```

[Back to documentation](../../04-websockets.md)
