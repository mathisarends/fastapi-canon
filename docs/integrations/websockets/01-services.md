# WebSocket methods and namespaces

Use `WebSocket` to declare the path clients connect to. Group the methods and
streams on that path by namespace.

## Define a method

Methods are async free functions. As in FastAPI, the signature is the contract:

- Named parameters form the `params` object. Defaults make them optional, and
  unknown names are rejected.
- A single Pydantic model parameter is the whole `params` object.
- `Annotated[T, Path()]` reads a path variable; see [mount endpoints](#mount-endpoints).
- `Inject[T]` parameters are dependencies; see [dependency injection](06-dependencies.md).

The return annotation describes the result.

```python
from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import (
    Composition,
    Feature,
    export_contracts,
    WebSocket,
)


class Task(BaseModel):
    id: int
    title: str


tasks = WebSocket("/rpc", default_namespace="tasks")


@tasks.method()
async def create(title: str, done: bool = False) -> Task:
    return Task(id=1, title=title)


@tasks.method()
async def health() -> None:
    return None


feature = Feature(name="tasks", sockets=[tasks])
app = Composition(features=(feature,)).build(FastAPI(title="Tasks"))
contract = export_contracts(
    app, kinds=("openrpc",), base_url="wss://api.example.com"
).openrpc
```

The methods are exposed as `tasks.create` and `tasks.health`. Use an explicit
decorator name when the Python and wire names should differ:

```python
@tasks.method("list", summary="List the current tasks.")
async def list_tasks() -> list[Task]:
    return []
```

If `summary` is omitted, the first line of the function docstring becomes the
contract summary.

## Namespaces

`default_namespace` prefixes the operations you register directly on the
socket. Omit it for root-level names. `socket.namespace(...)` takes the full
namespace and shares the same endpoint.

```python
socket = WebSocket("/rpc")
tasks = socket.namespace("tasks")
admin = socket.namespace("internal.admin")


@tasks.method()
async def count() -> int:
    return 3


@admin.method()
async def health() -> None:
    return None
```

The client can call `tasks.count` and `internal.admin.health` on `/rpc`.
Names must be unique within an endpoint. An operation cannot also be the
prefix of another one.

To reuse a group on several endpoints, declare it separately and pass it in
`namespaces=`. Use `WebSocketNamespace()` for unprefixed operations.

```python
from fastapi_canon import WebSocket, WebSocketNamespace

tasks = WebSocketNamespace("tasks")
admin = tasks.namespace("admin")


@admin.method
async def count() -> int:
    return 3


socket = WebSocket("/rpc", namespaces=[tasks])
```

`admin.name` is `"tasks.admin"`. Clients call `tasks.admin.count` on `/rpc`.
Use `group.include_namespace(tasks)` to nest a copy under another group.
On each endpoint, the group inherits the [errors](07-errors.md#share-errors) in the
socket's `raises=`.

## Mount endpoints

Pass the socket to `Feature(sockets=[socket])` after declaring the handlers.
To inherit a router's prefix and gates, use
[`router.include_websocket(socket)`](../../20-routers.md#mount-a-websocket-on-a-router).
[Inspect the mounts](../../23-checks-and-diagnostics.md#inspect-rpc-mounts)
if a method is missing.

Set the endpoint name, subprotocol, summary and version on the socket.
A [gate](06-dependencies.md#dishka) in `requires=` can supply a value once per connection.

```python
project = WebSocket(
    "/projects/{project_id}/rpc",
    name="project-rpc",
    subprotocol="rpc.v2",
    summary="Project control API.",
    version=2,
)
tasks = project.namespace("tasks")
```

Read path variables with `Path()`. Canon validates them before accepting the
connection. Use `Path(alias="projectId")` when the names differ.

```python
from typing import Annotated

from fastapi import Path


@tasks.method()
async def archive(task_id: int, project_id: Annotated[int, Path()]) -> None: ...
```

### Nested namespaces

Use a dotted name for a nested namespace. It inherits the socket's errors
and resolver scope. Register the socket once.

```python
voice = WebSocket("/rpc", default_namespace="voice", raises=(ResourceNotFoundError,))
turn = voice.namespace("voice.turn")


@turn.method()
async def start() -> None: ...  # voice.turn.start


feature = Feature(name="voice", sockets=[voice])
```

For a single nested operation, put the dot in its name:

```python
@voice.method("settings.update")
async def update_settings() -> None: ...  # voice.settings.update
```

A namespace can add its own errors with `raises=`.

## Dedicated connections

Use `connection="dedicated"` on a namespace when its server state lives as long as
the connection, such as a terminal. Its operations, including its children's,
then share one connection that the client opens per session:

```python
socket = WebSocket("/rpc")
terminal = socket.namespace("terminal", connection="dedicated")
```

The [`app-sdk`](../../06-codegen.md#rpc-connections) offers these operations only
on a session from `api.terminal.connect()`. With the standalone clients, open a
separate client for each session.

## Protocol version

Pass `version=2` to `WebSocket` when you change the wire contract. It appears
as `2.0.0` in OpenRPC.

## Request deadlines

Requests run without a limit by default. Set one for the mount and override it per
method. `None` disables it:

```python
from fastapi_canon.websockets import Limits

tasks = WebSocket(
    "/rpc", default_namespace="tasks", limits=Limits(request_timeout_seconds=30.0)
)


@tasks.method(timeout_seconds=5.0)
async def quick_lookup() -> str:
    return "ready"


@tasks.method(timeout_seconds=None)
async def long_running() -> None:
    await finish_long_running_work()


feature = Feature(name="tasks", sockets=[tasks])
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

Take the slot on the router and declare its error there:

```python
from fastapi import Depends
from fastapi_canon import Router

capacity = SharedCapacity(connections=200, requests=64)
tasks = WebSocket(
    "/rpc",
    default_namespace="tasks",
    middleware=[capacity],
    limits=Limits(max_pending_requests=128),
)

router = Router(
    dependencies=[Depends(capacity.connection_slot)], raises=[capacity_reached]
)
router.include_websocket(tasks)
```

The slot stays taken until the connection ends. Above the limit, Canon answers the
handshake with status 503. Each worker process counts separately. The request limit
only counts RPC calls.

- Put the [authentication gate](../../20-routers.md#protect-websocket-operations) in
  `requires=` on the same router. Refused clients then take no slot.
- Keep HTTP routes on another router, because every route on this one takes a slot.

## Idempotent methods

Declare `@tasks.method(idempotent=True)` when running a method twice has the same
effect as running it once. Clients may then [retry](08-clients.md#retry-calls) it
after an uncertain delivery. Canon does not deduplicate requests.

## Pydantic models

Field names are sent as written, so `project_id` stays `project_id`. For camelCase,
give your models a shared base with `alias_generator=to_camel` and regenerate the
clients. See [shared DTOs](../../06-codegen.md).

[Back to documentation](../../04-websockets.md)
