from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import FastAPI
from pydantic import BaseModel, Field

from fastapi_canon import APIRouter, Composition, Feature
from fastapi_canon.integrations.websockets import WebSocketChannel


class Opened(BaseModel):
    # Producers may omit the tag, so Pydantic does not list it as required.
    type: Literal["opened"] = "opened"
    id: str


class Closed(BaseModel):
    type: Literal["closed"] = "closed"
    reason: str


type SessionEvent = Annotated[Opened | Closed, Field(discriminator="type")]

sessions = WebSocketChannel(namespace="sessions")


@sessions.stream("changed", summary="Publish session changes.")
async def session_changes() -> AsyncIterator[SessionEvent]:
    yield Opened(id="session-1")


router = APIRouter()
router.include_channel(sessions, path="/rpc")


@router.get("/sessions/latest", operation_id="sessions.latest")
async def latest_session() -> Opened:
    """Return one union member outside the union."""
    return Opened(id="session-1")


app = Composition(features=[Feature(name="sessions", routers=[router])]).build(
    FastAPI(title="Sessions")
)
