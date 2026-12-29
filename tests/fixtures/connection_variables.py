from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import FastAPI, Path

from fastapi_canon import Composition, Feature, Inject, Router, WebSocket, public
from fastapi_canon.websockets import Socket

members = Router(requires=public, namespace="projects.members")
tasks = Router(requires=public, namespace="tasks")
status = Router(requires=public, namespace="status")
projects = Router(
    requires=public,
    namespace="projects",
    prefix="/projects",
    websocket=WebSocket("/{project_id}/session"),
    include=[members, tasks],
)


@projects.ws.method(requires=public)
async def rename(title: str, project_id: Annotated[str, Path()]) -> str:
    return f"{project_id}: {title}"


@projects.ws.stream(requires=public)
async def titles(project_id: Annotated[str, Path()]) -> AsyncIterator[str]:
    yield f"{project_id}: first"


@members.ws.method()
async def count(project_id: Annotated[str, Path()]) -> str:
    return f"{project_id}: 3"


@tasks.ws.method()
async def create(project_id: Annotated[str, Path()]) -> str:
    return f"{project_id}: created"


@projects.get("/ping")
async def ping() -> str:
    return "pong"


@projects.stream("/{project_id}/preview")
async def preview(project_id: str) -> AsyncIterator[bytes]:
    yield project_id.encode()


@projects.socket("/{project_id}/chat")
async def chat(project_id: str, socket: Inject[Socket]) -> None:
    await socket.send(project_id)


@status.ws.method()
async def ready() -> str:
    return "ready"


app = Composition(
    websocket=WebSocket(requires=public),
    features=[Feature(name="projects", routers=[projects, status])],
).build(FastAPI())
