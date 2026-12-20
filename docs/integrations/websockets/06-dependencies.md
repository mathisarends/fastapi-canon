# Dependency injection

Mark application services with `Inject[T]`. Canon resolves them by type and keeps
them out of the public contract.

```python
from fastapi_canon import Inject, WebSocketChannel


class TaskStore:
    async def create(self, title: str) -> int:
        return 1


tasks = WebSocketChannel(namespace="tasks")


@tasks.method()
async def create(title: str, store: Inject[TaskStore]) -> int:
    return await store.create(title)
```

Clients only send `title`.

## Context terms

Canon uses "context" for several mechanisms:

| Term | Declared with | When it runs | Supplies |
| --- | --- | --- | --- |
| Injected service | Dishka provider | When a handler asks for it | Services such as repositories |
| Connection context | `include_channel(..., context=async_function)` | Once per WebSocket, before acceptance | One typed value |
| Adapter hook | `CanonWebSocketRouter(context=..., hooks=(...))` | With the connection context | Inputs for the context function |
| Server values | `channel.create_server(context=object)` | When you build the server | Known objects, for tests and small applications |

Use `requires=` for access checks, not a context.

## Pass known values as context

For small applications and tests, pass an object or a type-to-value mapping to
the channel or endpoint server:

```python
store = TaskStore()
server = tasks.create_server(context={TaskStore: store})
response = await server.handle(
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tasks.create",
        "params": {"title": "Write docs"},
    }
)
```

Pass a single object to register it under its own type, or a mapping to register it
under a base class or protocol. Server values win over a resolver.

## Provide a resolver

A resolver implements one async method:

```python
class Resolver:
    async def resolve[T](self, dependency: type[T]) -> T: ...
```

Pass it as `resolver=` to `CanonWebSocketRouter` or `create_server()`. With
`Composition`, you do not need one.

## Resource scopes

Each method call enters the resolver's optional `enter_scope()` context manager, and
each connection its optional `enter_connection()`. Use them to clean up resources.

## Dishka

`Composition` uses Dishka automatically. Prepare a value once per connection when
several calls need it:

```python
from dataclasses import dataclass

from dishka import Provider, Scope, from_context, provide
from fastapi_canon import APIRouter, Inject


@dataclass(frozen=True)
class Project:
    key: str


async def prepare(project_id: int, account: Inject[Account]) -> Project:
    return Project(f"{account.name}/{project_id}")


class Resources(Provider):
    project = from_context(Project, scope=Scope.SESSION)

    @provide(scope=Scope.SESSION)
    def feed(self, project: Project) -> Feed:
        return Feed(project.key)


router = APIRouter()
router.include_channel(
    events, path="/projects/{project_id}", requires=signed_in, context=prepare
)
```

Add `Resources` to the feature's `providers`. Here `signed_in` supplies the
`Account`. Handlers can inject `Project` or `Feed`, and all calls on the connection
share them.

| Scope | Lives for |
| --- | --- |
| APP | The application |
| SESSION | One connection |
| REQUEST | One call, or the preparation before acceptance |

`prepare` runs in a REQUEST scope that closes before the connection is accepted.
Return plain data from it, not a session or another open resource.

## Reusable admission hooks

To split a context function into reusable parts, import `CanonWebSocketRouter` from
`fastapi_canon.websockets.adapters.fastapi` and pass `context=prepare` with
`hooks=(load_project,)`. The return type of a hook is available to the context and
to other hooks through `Inject[T]`.

## Authenticated connections

The [authenticated example](../../../examples/websockets/authenticated.py) checks
the Origin and a session cookie before acceptance and
[expires the connection](03-connections-and-events.md#authentication-and-credential-expiry)
with the session:

```console
uv run --frozen uvicorn examples.websockets.authenticated:app
```

Replace its in-memory sessions with your own service.

[Back to documentation](../../04-websockets.md)
