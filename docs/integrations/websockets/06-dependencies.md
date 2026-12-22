# Dependency injection

Mark application services with `Inject[T]`. Canon resolves them by type and keeps
them out of the public contract.

```python
from fastapi_canon import Inject, WebSocket


class TaskStore:
    async def create(self, title: str) -> int:
        return 1


socket = WebSocket("/rpc")
tasks = socket.namespace("tasks")


@tasks.method()
async def create(title: str, store: Inject[TaskStore]) -> int:
    return await store.create(title)
```

Clients only send `title`.

## Choose where a value comes from

| Value | Declare it with | When it runs |
| --- | --- | --- |
| A service, such as a repository | A Dishka provider | When a handler asks for it |
| A value for the whole connection | `WebSocket(..., context=async_function)` | Once per WebSocket, before acceptance |
| The signed-in user | [`requires=`](../../20-routers.md#protect-websocket-operations) | Before acceptance |
| A checked resource, such as a project | [A gate that returns it](../../05-composition.md#access-gates) | Before acceptance, or before each call |

## Dishka

`Composition` uses Dishka automatically. Prepare a value once per connection when
several calls need it:

```python
from dataclasses import dataclass

from dishka import Provider, Scope, from_context, provide
from fastapi_canon import Inject, WebSocket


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


events = WebSocket("/projects/{project_id}", requires=signed_in, context=prepare)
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

## Split a context function

A context function takes FastAPI dependencies, so move shared parts into their own
function:

```python
from typing import Annotated

from fastapi import Depends


async def load_project(project_id: int, store: Inject[ProjectStore]) -> ProjectRow:
    return await store.get(project_id)


async def prepare(row: Annotated[ProjectRow, Depends(load_project)]) -> Project:
    return Project(row.key)
```

Handlers can inject the returned `Project`, but not `ProjectRow`. To run code around
the whole connection, pass a `yield` dependency in
[`dependencies=`](01-services.md#capacity-across-connections).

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
