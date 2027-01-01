from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import Cookie, FastAPI, Header
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

from fastapi_canon import Application, Error, Feature, Router


class Member(BaseModel):
    first_name: str = Field(min_length=2)


class Address(BaseModel):
    street_name: str = Field(min_length=2)


class BankAccount(BaseModel):
    kind: Literal["bank"]
    account_id: int


class CardAccount(BaseModel):
    kind: Literal["card"]
    card_number: int


class Comment(BaseModel):
    comment_text: str = Field(min_length=2)
    child_comments: list[Comment] = []


class NewProject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_name: str
    members: list[Member] = []
    member_roles: dict[str, Member] = {}
    location: Address | dict[str, int] | None = None
    account: Annotated[
        BankAccount | CardAccount | None, Field(discriminator="kind")
    ] = None
    comments: list[Comment] = []

    @model_validator(mode="after")
    def _require_owner(self) -> NewProject:
        if self.project_name == "orphan":
            raise PydanticCustomError("owner_missing", "Add an owner")
        return self


class NameTaken(Exception):
    pass


name_taken = Error(error=NameTaken, code="project_name_taken", status=409)
projects = Router(namespace="projects")


@projects.post("/projects", raises=[name_taken])
async def create(
    body: NewProject,
    project_name: Annotated[int, Field(ge=1)] = 1,
    x_page_size: Annotated[int, Header()] = 1,
    visit_count: Annotated[int, Cookie()] = 1,
) -> int:
    if body.project_name == "taken":
        raise NameTaken
    return project_name + x_page_size + visit_count


@projects.delete("/projects/{project_id}")
async def remove(project_id: int) -> None:
    del project_id


@projects.get("/projects")
async def count() -> int:
    return 0


@projects.sse.post("/projects/events")
async def events(body: NewProject) -> AsyncIterator[int]:
    yield len(body.members)


@projects.ws.method()
async def rename(
    project: NewProject, revision_number: Annotated[int, Field(gt=0)]
) -> int:
    return len(project.members) + revision_number


@projects.ws.stream()
async def changes(project_id: int) -> AsyncIterator[int]:
    yield project_id


@projects.ws.method()
async def ping() -> int:
    return 1


app = Application(features=[Feature(name="projects", routers=[projects])]).build(
    FastAPI()
)
