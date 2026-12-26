from typing import Annotated, NewType
from uuid import UUID

from fastapi import FastAPI, Header, Query
from pydantic import BaseModel, Field

from fastapi_canon import Composition, Feature, Router

TaskId = NewType("TaskId", int)
UserId = NewType("UserId", int)
TeamKey = NewType("TeamKey", str)
TraceId = NewType("TraceId", UUID)
type TaskIds = list[TaskId]


class User(BaseModel):
    id: UserId


class Task(BaseModel):
    id: TaskId
    owner_id: UserId
    owner: User
    priority_id: int
    related: list[TaskId | None]
    teams: dict[str, TeamKey]
    parent: "Task | None" = None


class Assignment(BaseModel):
    owner: UserId = Field(
        validation_alias="assign_to", serialization_alias="assigned_to"
    )


tasks = Router(namespace="tasks")


@tasks.get("/tasks/{task_id}")
async def get(
    task_id: TaskId,
    owner_id: UserId | None = None,
    team: Annotated[TeamKey | None, Query(alias="group")] = None,
    trace_id: Annotated[TraceId | None, Header()] = None,
) -> Task:
    owner = User(id=owner_id or UserId(7))
    return Task(
        id=task_id,
        owner_id=owner.id,
        owner=owner,
        priority_id=1,
        related=[task_id, None],
        teams={"primary": team} if team else {},
    )


@tasks.post("/tasks")
async def save(body: Task) -> Task:
    return body


@tasks.post("/assign")
async def assign(body: Assignment) -> Assignment:
    return body


@tasks.get("/recent")
async def recent() -> TaskIds:
    return []


app = Composition(features=[Feature(name="tasks", routers=[tasks])]).build(FastAPI())
