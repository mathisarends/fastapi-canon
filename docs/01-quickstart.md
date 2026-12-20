# 1. Quickstart

Build a small Projects API with one HTTP route, one SSE stream and one WebSocket
method that share an error. Then generate typed clients for it.

This guide uses the unreleased [transport imports](24-upgrading.md#unreleased-transports)
and [keyword-only error mappings](24-upgrading.md#unreleased-error-mappings).

```console
uv add fastapi-canon
uv add --dev "fastapi-canon[codegen]" uvicorn
```

Put everything below in `src/app.py` (and an empty `src/__init__.py`). The
finished version is the [Projects example](../examples/canonical_errors/README.md).

## Step 1: a route with a public error

```python
from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import APIRouter, Composition, Error, ErrorOptions, Feature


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
router = APIRouter(namespace="projects")


def require_project(project_id: int) -> None:
    if project_id == 0:
        raise ProjectMissing()


@router.get("/projects/{project_id}", tags=["projects"], raises=[project_missing])
async def get(project_id: int) -> Project:
    require_project(project_id)
    return Project(id=project_id)
```

`GET /projects/0` returns a 404 `application/problem+json` response, and
OpenAPI documents it. The exception stays plain Python.
The namespace and function name form the operation ID `projects.get`.
Use an explicit `operation_id="projects.get"` to keep that ID when renaming it.

## Step 2: a typed stream

```python
from collections.abc import AsyncIterator

from fastapi import Depends
from fastapi.sse import EventSourceResponse


class ProjectEvent(BaseModel):
    sequence: int


@router.get(
    "/projects/{project_id}/events",
    tags=["projects"],
    response_class=EventSourceResponse,
    dependencies=[Depends(require_project)],
    raises=[project_missing],
)
async def events(project_id: int) -> AsyncIterator[ProjectEvent]:
    yield ProjectEvent(sequence=1)
    if project_id == 2:
        raise ProjectMissing()
```

The dependency runs before the stream starts, so project `0` still gets an HTTP
404. Project `2` fails mid-stream: clients receive a typed problem instead of a
silently closed connection.

## Step 3: a WebSocket method

```python
from fastapi_canon import WebSocketChannel

projects = WebSocketChannel(namespace="projects")


@projects.method(raises=[project_missing])
async def cancel(project_id: int) -> None:
    require_project(project_id)


router.include_channel(projects, path="/ws")
```

The same `project_missing` error now covers HTTP, SSE and RPC.

## Step 4: compose and run

```python
app = Composition(
    features=(Feature(name="projects", routers=[router]),),
    errors=ErrorOptions(type_base="https://api.example.com/problems"),
).build(FastAPI())
```

```console
uv run uvicorn src.app:app --reload
```

`build` checks composition before the app starts. Use the source check below
to find exceptions missing from operation declarations.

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
uv run fastapi-canon check errors src --strict --require-complete
```

---

[Learning path](README.md) · Next: [2. Errors](02-errors.md)
