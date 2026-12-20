# fastapi-canon

[![PyPI version](https://img.shields.io/pypi/v/fastapi-canon?style=for-the-badge&logo=pypi&logoColor=white&color=3776AB)](https://pypi.org/project/fastapi-canon/)
[![Python versions](https://img.shields.io/pypi/pyversions/fastapi-canon?style=for-the-badge&logo=python&logoColor=white&color=3776AB)](https://pypi.org/project/fastapi-canon/)
[![CI status](https://img.shields.io/github/actions/workflow/status/mathisarends/fastapi-canon/ci.yml?branch=main&style=for-the-badge&logo=githubactions&logoColor=white&label=CI)](https://github.com/mathisarends/fastapi-canon/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-22c55e?style=for-the-badge)](https://github.com/mathisarends/fastapi-canon/blob/main/LICENSE)

**The parts every large FastAPI app ends up writing, written once.**

FastAPI gives you great endpoints. As an app grows, you also need consistent
errors, access rules, streams that fail cleanly, a WebSocket protocol and
clients that stay in sync. Most teams invent these again in every project.

Canon is one *canonical* answer to each of them. You declare errors, access
rules and streams in Python types, and the same declarations drive runtime
behavior, API contracts and generated clients. It is still FastAPI: your app,
your routes, your `Depends`.

| You need | With Canon |
| --- | --- |
| The same error format everywhere | [Declare an `Error` once](#errors) |
| Access rules you can't forget | [Put a gate on the router](#authentication) |
| Streams that don't just go silent | [Typed SSE with a defined ending](#streams) |
| Calls over WebSockets | [Typed methods instead of a message loop](#websockets) |
| Clients that match the server | [Generate Python and TypeScript](#clients) |
| Structure beyond one `main.py` | [Compose features](#composition) |

This tasks app uses [Canon 0.39.0](https://github.com/mathisarends/fastapi-canon/blob/main/docs/24-upgrading.md#upgrade-to-0390).

## Errors

Raise plain exceptions. Declare once what the client may see.

```python
class TaskMissing(Exception):
    pass


task_missing = Error(error=TaskMissing, status=404, code="task_missing")
```

Clients receive [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html) Problem
Details, and OpenAPI documents them. The same `task_missing` works for HTTP, SSE
and WebSockets. [Errors guide →](https://github.com/mathisarends/fastapi-canon/blob/main/docs/02-errors.md)

## Authentication

You decide how users log in. Canon makes sure the rule applies everywhere.

```python
@authenticated(error=login_required)
async def signed_in(
    connection: HTTPConnection, auth: Inject[Authentication]
) -> Account:
    return await auth.authenticate(connection.headers.get("authorization"))


@gate(requires=signed_in, raises=[task_missing])
async def can_read(
    task_id: int, user: Inject[Account], access: Inject[TaskAccess]
) -> bool:
    return await access.can_read(task_id, user.id)


router = APIRouter(prefix="/tasks/{task_id}", namespace="tasks", requires=can_read)


@router.get("")
async def get(task_id: int, service: Inject[TaskService]) -> Task:
    return await service.get(task_id)
```

Every route on this router checks access, and the 401, 403 and 404 responses
document themselves. [Access gates guide →](https://github.com/mathisarends/fastapi-canon/blob/main/docs/05-composition.md#access-gates)

## Streams

Yield Pydantic models for tokens, progress or live updates.

```python
@router.get("/events", response_class=EventSourceResponse)
async def events(task_id: int, feed: Inject[TaskEvents]) -> AsyncIterator[TaskUpdated]:
    async for update in feed.watch(task_id):
        yield update
```

A stream ends with a completion event or a typed problem, so clients can tell
"done" from "connection lost". [Streaming guide →](https://github.com/mathisarends/fastapi-canon/blob/main/docs/03-streaming.md)

## WebSockets

Write functions, not a `while True` loop with hand-made message types.

```python
channel = WebSocketChannel(namespace="tasks")


@channel.method(raises=[task_missing])
async def complete(task_id: int, service: Inject[TaskService]) -> Task:
    return await service.complete(task_id)


@channel.stream()
async def history(task_id: int, feed: Inject[TaskEvents]) -> AsyncIterator[TaskUpdated]:
    async for update in feed.watch(task_id):
        yield update
```

Canon handles request IDs, concurrent calls, cancellation and errors over one
connection. [WebSockets guide →](https://github.com/mathisarends/fastapi-canon/blob/main/docs/04-websockets.md)

## Clients

`fastapi-canon generate` turns all of this into one client.

```python
async with ApiClient("http://localhost:8000") as api:
    task = await api.tasks.get(task_id=1)  # HTTP
    async for event in api.tasks.events(task_id=1):  # SSE
        print(event.title)
    await api.tasks.complete(task_id=1)  # WebSocket
```

TypeScript works the same way. Run `fastapi-canon generate --check` in CI to
catch drift. [Client generation guide →](https://github.com/mathisarends/fastapi-canon/blob/main/docs/06-codegen.md)

## Composition

A feature bundles its routes and services. Canon assembles the app.

```python
api = APIRouter()
api.include_router(router)
api.include_channel(channel, path="/ws", requires=signed_in)
tasks = Feature(name="tasks", routers=[api], providers=[TaskProvider])
app = Composition(features=[tasks]).build(FastAPI())
```

Missing services, wrong scopes and conflicting routes fail at build time, not on
the first request. [Composition guide →](https://github.com/mathisarends/fastapi-canon/blob/main/docs/05-composition.md)

**Also included:** [database and migrations](https://github.com/mathisarends/fastapi-canon/blob/main/docs/09-database.md) ·
[OpenTelemetry](https://github.com/mathisarends/fastapi-canon/blob/main/docs/10-observability.md) · [MCP tools](https://github.com/mathisarends/fastapi-canon/blob/main/docs/12-mcp.md) ·
[file uploads](https://github.com/mathisarends/fastapi-canon/blob/main/docs/08-file-transfers.md)

## Get started

```console
uv add fastapi-canon
uv add --dev "fastapi-canon[codegen]"
```

Python 3.12–3.15. Start with the [quickstart](https://github.com/mathisarends/fastapi-canon/blob/main/docs/01-quickstart.md). You can also
build a composition into an existing app: its routes keep working, and their
errors become Problem Details too.

[Guides](https://github.com/mathisarends/fastapi-canon/blob/main/docs/README.md) · [Examples](https://github.com/mathisarends/fastapi-canon/blob/main/examples/README.md) ·
[Compatibility](https://github.com/mathisarends/fastapi-canon/blob/main/docs/25-compatibility.md) · [Upgrading](https://github.com/mathisarends/fastapi-canon/blob/main/docs/24-upgrading.md) ·
[Changelog](https://github.com/mathisarends/fastapi-canon/blob/main/CHANGELOG.md)
