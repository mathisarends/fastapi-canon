from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel, Field

from fastapi_canon import Composition, Error, Feature, Router, WebSocket, public


class Member(BaseModel):
    member_id: int
    screen_name: str = Field(alias="screen-name")


class ProjectInfo(BaseModel):
    project_id: int
    size: int = Field(alias="größe")
    unit: str = Field(alias="maß_einheit")
    length: int = Field(alias="la\u0308nge_in_cm")
    member_list: list[Member]
    by_name: dict[str, Member]
    extra_labels: dict[str, str]
    active_member: Member | None


class Gone(Exception):
    pass


class GoneFields(BaseModel):
    replacement_id: int


gone = Error(
    error=Gone,
    status=404,
    code="project_gone",
    title="Gone",
    extensions_model=GoneFields,
    extensions={"replacement_id": 42},
)
projects = Router(requires=public, namespace="projects")


@projects.post("/project", raises=[gone])
async def save(body: ProjectInfo) -> ProjectInfo:
    if body.project_id == 0:
        raise Gone
    return body


@projects.post("/project/events", response_class=EventSourceResponse, raises=[gone])
async def events(body: ProjectInfo) -> AsyncIterator[ProjectInfo]:
    if body.project_id == 0:
        raise Gone
    yield body


@projects.ws.method(raises=[gone])
async def mirror(project_info: ProjectInfo) -> ProjectInfo:
    if project_info.project_id == 0:
        raise Gone
    return project_info


@projects.ws.stream()
async def changes(project_info: ProjectInfo) -> AsyncIterator[ProjectInfo]:
    yield project_info


@projects.socket("/projects/{room_id}/echo")
async def echo(message: ProjectInfo, room_id: str) -> ProjectInfo:
    return message


app = Composition(
    websocket=WebSocket(requires=public),
    features=[Feature(name="projects", routers=[projects])],
).build(FastAPI())
