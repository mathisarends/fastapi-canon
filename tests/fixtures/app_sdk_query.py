from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import FastAPI, Header, Query
from pydantic import BaseModel

from fastapi_canon import Application, CanonResponse, Error, Feature, Router


class ProjectMissing(Exception):
    pass


missing = Error(error=ProjectMissing, code="project_missing", status=404)


class Project(BaseModel):
    id: int
    name: str
    archived: bool = False


class Rename(BaseModel):
    name: str


class Search(BaseModel):
    text: str


class Member(BaseModel):
    user_id: str
    role: str


class Invitation(BaseModel):
    user_id: str


class Changed(BaseModel):
    project_id: int


class Status(BaseModel):
    ready: bool


root = Router()
projects = Router(prefix="/projects", namespace="projects")
members = Router(prefix="/projects/{project_id}/members", namespace="projects.members")


@root.get("/status")
async def status() -> Status:
    return Status(ready=True)


@root.post("/reset")
async def reset() -> None: ...


@projects.get("")
async def list_projects(
    archived: Annotated[bool | None, Query()] = None,
    limit: Annotated[int, Query(ge=1)] = 20,
    tenant: Annotated[str | None, Header()] = None,
) -> list[Project]:
    return [Project(id=1, name=tenant or "first", archived=bool(archived))][:limit]


@projects.get("/current", deprecated=True)
async def current() -> Project | None:
    return None


@projects.get("/ping")
async def ping() -> None: ...


@projects.get("/export", response=CanonResponse.binary("application/zip"))
async def export() -> bytes:
    return b""


@projects.get("/{project_id}", raises=[missing])
async def get(project_id: int) -> Project:
    if project_id == 404:
        raise ProjectMissing
    return Project(id=project_id, name="one")


@projects.patch("/{project_id}", raises=[missing])
async def rename(project_id: int, body: Rename) -> Project:
    return Project(id=project_id, name=body.name)


@projects.delete("/{project_id}", status_code=204)
async def remove(project_id: int) -> None: ...


@projects.post("/search", deprecated=True)
async def search(body: Search) -> list[Project]:
    return [Project(id=1, name=body.text)]


@projects.post("/archive")
async def archive(before: Annotated[int | None, Query()] = None) -> list[Project]:
    return [Project(id=before or 0, name="old", archived=True)]


@projects.sse.get("/changes")
async def changes() -> AsyncIterator[Changed]:
    yield Changed(project_id=1)


@members.get("")
async def list_members(
    project_id: int, role: Annotated[str | None, Query()] = None
) -> list[Member]:
    return [Member(user_id=str(project_id), role=role or "owner")]


@members.post("")
async def invite(project_id: int, body: Invitation) -> Member:
    return Member(user_id=body.user_id, role=str(project_id))


app = Application(
    features=[Feature(name="projects", routers=[root, projects, members])]
).build(FastAPI())
