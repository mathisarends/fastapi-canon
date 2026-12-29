# 1. Quickstart

Build a small Projects API with one HTTP route, one event stream and one WebSocket
method that share an error. Then generate typed clients for it.

```console
uv add "fastapi-canon[server]~=0.52.0"
uv add --dev "fastapi-canon[codegen]~=0.52.0"
```

Put everything below in `src/app.py` (and an empty `src/__init__.py`). The
finished version is the [Projects example](../examples/canonical_errors/README.md).

## Step 1: a route with a public error

```python
from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import (
    Composition,
    Error,
    ErrorOptions,
    Feature,
    Inject,
    Router,
    gate,
)


class ProjectMissing(Exception):
    pass


class Project(BaseModel):
    id: int


project_missing = Error(
    error=ProjectMissing,
    status=404,
    code="project_missing",
    title="Project not found",
    detail="Choose another project.",
)
router = Router(namespace="projects")


@gate(raises=[project_missing])
async def accessible_project(project_id: int) -> Project:
    if project_id == 0:
        raise ProjectMissing()
    return Project(id=project_id)


@router.get("/projects/{project_id}", tags=["projects"], requires=accessible_project)
async def get(project: Inject[Project]) -> Project:
    return project
```

The [gate](15-authentication.md) runs first and hands the project to the handler.

`GET /projects/0` returns a documented 404 problem. The operation ID is `projects.get`.

## Step 2: a typed event stream

```python
from collections.abc import AsyncIterator

from fastapi.sse import EventSourceResponse


class ProjectEvent(BaseModel):
    sequence: int


@router.get(
    "/projects/{project_id}/events",
    tags=["projects"],
    response_class=EventSourceResponse,
    requires=accessible_project,
    raises=[project_missing],
)
async def events(project: Inject[Project]) -> AsyncIterator[ProjectEvent]:
    yield ProjectEvent(sequence=1)
    if project.id == 2:
        raise ProjectMissing()
```

The gate runs before the event stream starts, so project `0` still gets an HTTP
404. Project `2` fails mid-stream: clients receive a typed problem instead of a
silently closed connection.

## Step 3: a WebSocket method

```python
@router.ws.method(requires=accessible_project)
async def cancel(project_id: int, project: Inject[Project]) -> None:
    print(f"Cancelled project {project.id}")
```

Clients call `projects.cancel` at `/ws`. One gate and one error now cover all three
transports.

## Step 4: compose and run

```python
from fastapi_canon import WebSocket, public

app = Composition(
    websocket=WebSocket(requires=public),
    features=(Feature(name="projects", routers=[router]),),
    errors=ErrorOptions(type_base="https://api.example.com/problems"),
).build(FastAPI())
```

```console
uv run fastapi-canon serve --app src.app:app
```

## Step 5: generate a client

Save this as `fastapi-canon.toml` next to `src/`.

```toml
[codegen]
version = 2
app = "src.app:app"

[codegen.targets.python]
generator = "app-sdk"
language = "python"
output = "generated"
```

```console
uv run fastapi-canon generate
uv add httpx2 websockets
```

Save this as `generated/watch.py` so Python can import `api_client`.

```python
import asyncio
from api_client import ApiClient


async def main() -> None:
    async with ApiClient("http://127.0.0.1:8000") as api:
        project = await api.projects.get(project_id=1)
        async for event in api.projects.events(project_id=project.id):
            print(event.sequence)
        await api.projects.cancel(project_id=project.id)


asyncio.run(main())
```

With Uvicorn running, `uv run generated/watch.py` prints `1`.

[Generate the TypeScript client](06-codegen.md#configure) for the same app.

## Step 6: check for drift and undeclared errors

```console
uv run fastapi-canon generate --check --diff
uv run fastapi-canon check errors src --fail-on warning --require-complete
```

---

[Docs](README.md) · Next: [2. Errors](02-errors.md)
