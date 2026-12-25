# Dependency injection

Mark application services with `Inject[T]`. Canon resolves them by type and keeps
them out of the public contract.

```python
from fastapi_canon import Inject, Router


class TaskStore:
    async def create(self, title: str) -> int:
        return 1


tasks = Router(namespace="tasks")


@tasks.ws.method()
async def create(title: str, store: Inject[TaskStore]) -> int:
    return await store.create(title)
```

Clients only send `title`.

## Choose where a value comes from

| Value | Declare it with | When it runs |
| --- | --- | --- |
| A service, such as a repository | A Dishka provider | When a handler asks for it |
| The signed-in user | [`requires=`](../../20-routers.md#protect-websocket-operations) on the router that owns the connection | Before acceptance |
| A value for the connection, such as a project | [A gate that returns it](../../05-composition.md#access-gates), on the `WebSocket` | Once per WebSocket, before acceptance |
| A value for one call | The same gate on the method, or on a router that joins a connection | Before each call |

## Dishka

`Composition` uses Dishka automatically. Prepare a value once per connection when
several calls need it:

```python
from dataclasses import dataclass

from dishka import Provider, Scope, from_context, provide
from fastapi_canon import Inject, Router, WebSocket, gate


@dataclass(frozen=True)
class Project:
    key: str


@gate(requires=signed_in)
async def accessible_project(project_id: int, account: Inject[Account]) -> Project:
    return Project(f"{account.name}/{project_id}")


class Resources(Provider):
    project = from_context(Project, scope=Scope.SESSION)

    @provide(scope=Scope.SESSION)
    def feed(self, project: Project) -> Feed:
        return Feed(project.key)


events = Router(
    websocket=WebSocket("/projects/{project_id}", requires=accessible_project),
    include=[tasks],
)
```

Add `Resources` to the feature's `providers`. Here `signed_in` supplies the
`Account`. Handlers can inject `Project` or `Feed`, and all calls on the connection
share them. For short work in a long-lived handler, inject
[`ServiceScope[T]` or `Scoped[T]`](../../09-database.md#short-scopes-for-workers-and-streams).
Each use opens a fresh REQUEST under the connection's SESSION.

| Scope | Lives for |
| --- | --- |
| APP | The application |
| SESSION | One connection |
| REQUEST | One call, or the preparation before acceptance |

`accessible_project` runs in a REQUEST scope that closes before the connection is accepted.
Return plain data from it, not a session or another open resource.

To run code around the whole connection, pass a `yield` dependency to
[`Router(dependencies=...)`](01-methods-and-namespaces.md#capacity-across-connections) on the
router that owns it.

## Authenticated connections

The [authenticated example](../../../examples/websockets/authenticated.py) checks
the Origin and a session cookie before acceptance and
[expires the connection](03-connections-and-lifecycle.md#authentication-and-credential-expiry)
with the session:

```console
uv run --frozen uvicorn examples.websockets.authenticated:app
```

Replace its in-memory sessions with your own service.

[Back to documentation](../../04-websockets.md)
