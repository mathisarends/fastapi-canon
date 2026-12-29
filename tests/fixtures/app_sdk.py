from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import FastAPI
from pydantic import BaseModel, Field

from fastapi_canon import Composition, Feature, Router, WebSocket, public


class Opened(BaseModel):
    type: Literal["opened"] = "opened"
    id: str


class Closed(BaseModel):
    type: Literal["closed"] = "closed"
    reason: str


type SessionEvent = Annotated[Opened | Closed, Field(discriminator="type")]

sessions = Router(requires=public, namespace="sessions")


@sessions.ws.stream(name="changed", summary="Publish session changes.")
async def session_changes() -> AsyncIterator[SessionEvent]:
    yield Opened(id="session-1")


router = Router(requires=public)


@router.get(
    "/sessions/latest",
    operation_id="sessions.latest",
    summary="Return one union member outside the union.",
)
async def latest_session() -> Opened:
    return Opened(id="session-1")


app = Composition(
    websocket=WebSocket(requires=public),
    features=[Feature(name="sessions", routers=[router, sessions])],
).build(FastAPI(title="Sessions"))
