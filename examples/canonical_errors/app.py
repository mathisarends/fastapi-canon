from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel

from fastapi_canon import (
    Composition,
    Error,
    ErrorOptions,
    Feature,
    Inject,
    Router,
    WebSocket,
    WebSocketNamespace,
    gate,
)


class ProjectMissing(Exception):
    pass


class MissingFields(BaseModel):
    replacement: str | None = None


class Project(BaseModel):
    id: int


class ProjectEvent(BaseModel):
    sequence: int


project_missing = Error(
    error=ProjectMissing,
    status=404,
    code="project_missing",
    title="Project not found",
    detail="Choose another project.",
    extensions_model=MissingFields,
    extensions={"replacement": None},
)
router = Router(namespace="projects")
projects = WebSocketNamespace("projects")


@gate(raises=[project_missing])
async def accessible_project(project_id: int) -> Project:
    if project_id == 0:
        raise ProjectMissing("private database information")
    return Project(id=project_id)


@router.get("/projects/{project_id}", tags=["projects"], requires=accessible_project)
async def get(project: Inject[Project]) -> Project:
    return project


@router.get(
    "/projects/{project_id}/events",
    response_class=EventSourceResponse,
    tags=["projects"],
    requires=accessible_project,
    raises=[project_missing],
)
async def events(project: Inject[Project]) -> AsyncIterator[ProjectEvent]:
    yield ProjectEvent(sequence=1)
    if project.id == 2:
        raise ProjectMissing("private database information")


@projects.method(requires=accessible_project)
async def cancel(project_id: int, project: Inject[Project]) -> None:
    print(f"Cancelled project {project.id}")


socket = WebSocket("/ws", namespaces=[projects])
feature = Feature(name="projects", routers=[router], sockets=[socket])


def create_app() -> FastAPI:
    return Composition(
        features=(feature,),
        errors=ErrorOptions(type_base="https://api.example.com/problems"),
    ).build(FastAPI(title="Projects"))


app = create_app()
