# Dependency injection

Application objects do not belong in the public request schema. Mark them with
`Inject[T]`; fastapi_canon.websockets resolves them by their concrete type and passes them to
the handler.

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

`store` is invisible to callers and to OpenRPC. Only `title` is serialized on
the wire.

## Context terms

Canon uses "context" for two different mechanisms. Both are named after what they
supply to handlers, not after when they run:

| Term | Declared with | When it runs | Supplies |
| --- | --- | --- | --- |
| Connection context | `include_channel(..., context=async_function)` or a socket decorator's `context=` | Once per WebSocket, before acceptance | One typed value from the function's return annotation, available as `Inject[T]` |
| Adapter hook | `CanonWebSocketRouter(context=..., hooks=(function, ...))` | During that preparation, only when reachable | Reusable typed values, looked up by return type; requires `context=` |
| Injected service | Dishka provider or an adapter resolver | On demand when a handler asks for `Inject[T]` | Application services such as repositories |
| Server values | `channel.create_server(context=object_or_mapping)` | Fixed when the server is built | Known objects, by concrete type or by an explicit type mapping; for small applications and tests |

A connection context is a function that prepares a value per connection. Server
values are plain objects supplied up front, and they take precedence over a
resolver. The keyword is the same only because each supplies "context" values to
handlers; the parameters accept different shapes and are not interchangeable.
Use `requires=` for access checks. Pass the preparation function to the mount's
`context=`. A standalone `create_server(context=...)` receives prepared objects.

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

A single object is registered under its concrete type. A mapping is useful
when several dependencies are needed or a value is registered against a base
class or protocol.

## Provide a resolver

A resolver implements one async method:

```python
class Resolver:
    async def resolve[T](self, dependency: type[T]) -> T: ...
```

Pass it as `resolver=` to `CanonWebSocketRouter`, a protocol-level endpoint, or
`create_server()`. A synchronous or asynchronous callable taking the
requested type is accepted as a lightweight alternative.

Context values take precedence over the resolver. `Connection` is also made
available by type for the lifetime of that connection.

## Resource scopes

Every method enters its channel's resolver scope. The default `call_scope`
looks for an optional `enter_scope()` async context manager on the resolver,
which makes request-scoped cleanup possible:

```python
channel = WebSocketChannel(namespace="tasks", resolver_scope=call_scope)
```

After acceptance, Canon enters the resolver's optional `enter_connection()`
context for the socket lifetime. Each message or binary stream also enters
its channel's resolver scope.

## Dishka

`Composition` uses Dishka automatically. Put access checks in `requires=`.
Prepare a typed value once per connection when several calls need the same data.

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
application's `Account`. Handlers can request `Inject[Project]` or `Inject[Feed]`.
Dishka builds the feed on first use and shares it until disconnect. Use a
generator provider with `finally` for resources that need cleanup.

Preparation uses a short REQUEST scope that closes before acceptance, including
on failure or cancellation. Return data that outlives that scope. Serving
opens its own SESSION scope and a child REQUEST scope per call.

## Reusable admission hooks

For a custom preparation graph, import `CanonWebSocketRouter` from
`fastapi_canon.websockets.adapters.fastapi`. Pass `context=prepare` and
`hooks=(load_project,)`. A hook's concrete return annotation supplies an
`Inject[T]` input to the context or another hook. Each reachable hook runs
once. Duplicate result types, cycles and generator hooks fail at registration.
A failing hook stops preparation. The adapter also accepts a custom `resolver=`.

## Authenticated connections

The [authenticated example](../../../examples/websockets/authenticated.py)
checks an Origin allowlist and a session cookie before acceptance. The gates
declare the HTTP 403 and 401 responses. The authenticator also sets
[connection expiry](03-connections-and-events.md#authentication-and-credential-expiry).
The APP session store is shared and each call gets a REQUEST-scoped service.

Run from the repository root with
`uv run --frozen uvicorn examples.websockets.authenticated:app`.
The in-memory demo session is for illustrating integration; use the application's
session service and explicit production Origin allowlist. The tests cover denied
handshakes, an authenticated call, and expiry of an established connection.

[Back to documentation](../../04-websockets.md)
