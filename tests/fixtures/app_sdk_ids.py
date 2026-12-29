from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated, NewType
from uuid import UUID

from fastapi import FastAPI, Header, Query
from pydantic import BaseModel, Field

from fastapi_canon import Composition, Feature, Router, WebSocket, public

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


@dataclass(frozen=True, slots=True)
class Link:
    task_id: TaskId
    owners: list[UserId | None]


@dataclass(frozen=True, slots=True)
class Page[T]:
    items: list[T]


@dataclass(frozen=True, slots=True)
class Entry:
    id: TaskId


tasks = Router(requires=public, namespace="tasks")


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


@tasks.get("/page")
async def page() -> Page[Entry]:
    return Page([Entry(TaskId(42))])


@tasks.ws.method()
async def latest() -> Entry:
    return Entry(TaskId(42))


@tasks.post("/link")
async def link(body: Link) -> Link:
    return body


@tasks.ws.method()
async def select(task_id: TaskId, team: TeamKey | None = None) -> TaskId:
    return task_id


@tasks.ws.method()
async def owners() -> list[UserId | None]:
    return [UserId(7), None]


@tasks.ws.method()
async def follow(link: Link) -> TaskId:
    return link.task_id


@tasks.ws.stream()
async def changes(task_id: TaskId) -> AsyncIterator[TaskId]:
    yield task_id


@tasks.socket("/tasks/{task_id}/watch")
async def watch(message: Link, task_id: TaskId) -> User:
    return User(id=message.owners[0] or UserId(7))


@tasks.socket("/tasks/echo")
async def echo(message: TaskId) -> TaskId:
    return message


app = Composition(
    websocket=WebSocket(requires=public),
    features=[Feature(name="tasks", routers=[tasks])],
).build(FastAPI())

ChannelId = NewType("ChannelId", str)
channels = Router(requires=public, namespace="channels")


@channels.ws.method()
async def current() -> ChannelId:
    return ChannelId("main")


only = Composition(
    websocket=WebSocket(requires=public),
    features=[Feature(name="channels", routers=[channels])],
).build(FastAPI())

mixed = Router(requires=public, namespace="mixed")


@mixed.ws.method()
async def resolve(key: TaskId | UserId) -> dict[TeamKey, TaskId]:
    return {TeamKey("team"): TaskId(key)}


@mixed.ws.method()
async def pair() -> tuple[TaskId, UserId]:
    return TaskId(1), UserId(7)


ambiguous = Composition(
    websocket=WebSocket(requires=public),
    features=[Feature(name="mixed", routers=[mixed])],
).build(FastAPI())
