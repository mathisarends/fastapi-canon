from collections.abc import AsyncIterator

from fastapi import FastAPI
from pydantic import BaseModel
from starlette.requests import HTTPConnection

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Router,
    WebSocket,
    authenticated,
    gate,
    public as public_access,
)


class LoginRequired(Exception):
    pass


class TaskMissing(Exception):
    pass


class TaskLocked(Exception):
    pass


class Account:
    pass


class Task:
    pass


class MissingFields(BaseModel):
    task_id: int


login = Error(error=LoginRequired, code="login_required", status=401)
missing = Error(
    error=TaskMissing,
    code="task_missing",
    status=404,
    extensions_model=MissingFields,
    extensions={"task_id": 42},
)
locked = Error(error=TaskLocked, code="task_locked", status=409)


@authenticated(denied=login)
async def signed_in(connection: HTTPConnection) -> Account:
    if (
        "authorization" not in connection.headers
        and "ticket" not in connection.query_params
    ):
        raise LoginRequired
    return Account()


@gate(requires=signed_in, raises=[missing])
async def visible(task_id: int) -> Task:
    if task_id == 42:
        raise TaskMissing
    return Task()


tasks = Router(namespace="tasks")
public = Router(requires=public_access)
audit = Router(requires=public_access, raises=[missing])


@tasks.get("/tasks/{task_id}", requires=visible)
async def get() -> str:
    return "available"


@tasks.delete("/tasks/{task_id}", requires=visible, raises=[locked])
async def delete() -> None:
    raise TaskLocked


@tasks.ws.stream(requires=visible, raises=[locked])
async def changes(task_id: int) -> AsyncIterator[int]:
    yield task_id
    raise TaskLocked


@public.get("/health")
async def health() -> bool:
    return True


@audit.get("/history")
async def history() -> str:
    return "updated"


app = Composition(
    websocket=WebSocket(requires=public_access),
    features=[
        Feature(name="tasks", routers=[tasks, public]),
        Feature(name="audit", routers=[audit], raises=[locked]),
    ],
).build(FastAPI())
