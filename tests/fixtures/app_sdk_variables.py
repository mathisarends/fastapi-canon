from collections.abc import AsyncIterator
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, Path, Query

from fastapi_canon import Composition, Feature, Inject, Router, WebSocket, gate, public
from fastapi_canon.websockets import Socket


class Mode(StrEnum):
    NARROW = "narrow"
    WIDE = "wide open!"


class Theme(StrEnum):
    DARK = "dark"
    LIGHT = "light"


class Layout(StrEnum):
    GRID = "grid"
    LIST = "list"


@gate()
def existing_task(task_id: int, theme: Annotated[Theme, Query()] = Theme.DARK) -> bool:
    return task_id > 0


tasks = Router(
    namespace="tasks",
    prefix="/tasks/{task_id}/{ratio}/{owner}/{day}/{at}/{mode}/{size}/{label}",
    requires=existing_task,
)


@tasks.get("/details", operation_id="tasks.details")
async def details(
    ratio: float,
    owner: UUID,
    day: date,
    at: datetime,
    mode: Mode,
    size: Literal["s", "l"],
    label: str,
) -> str:
    return repr((ratio, owner, day, at, mode, size, label))


@tasks.stream("/preview", media_type="video/mp4")
async def preview(
    ratio: float,
    owner: UUID,
    day: date,
    at: datetime,
    mode: Mode,
    size: Literal["s", "l"],
    label: str,
) -> AsyncIterator[bytes]:
    yield repr((ratio, owner, day, at, mode, size, label)).encode()


@tasks.socket("/chat")
async def chat(
    ratio: float,
    owner: UUID,
    day: date,
    at: datetime,
    mode: Mode,
    size: Literal["s", "l"],
    label: str,
    socket: Inject[Socket],
) -> None:
    await socket.send(repr((ratio, owner, day, at, mode, size, label)))


board = Router(
    namespace="board",
    websocket=WebSocket(
        "/projects/{project_id}/{layout}/board", requires=public, session=True
    ),
)


@board.ws.method(requires=public)
async def describe(
    project_id: Annotated[int, Path()], layout: Annotated[Layout, Path()]
) -> str:
    return repr((project_id, layout))


projects = Router(
    namespace="projects",
    prefix="/projects",
    websocket=WebSocket("/{project_id}/{owner}/{at}/session", requires=public),
)


@projects.ws.method(requires=public)
async def rename(
    title: str,
    project_id: Annotated[int, Path()],
    owner: Annotated[UUID, Path()],
    at: Annotated[datetime, Path()],
) -> str:
    return f"{project_id + 1} {owner.int} {at.isoformat()}: {title}"


app = Composition(
    features=[Feature(name="tasks", routers=[tasks, board, projects])]
).build(FastAPI())
