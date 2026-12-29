from collections.abc import AsyncIterator
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel, ConfigDict, Field

from fastapi_canon import Composition, Feature, Router, WebSocket, public


class Density(StrEnum):
    COMPACT = "compact"
    COMFORTABLE = "comfortable"


class Theme(BaseModel):
    name: str = "light"
    scale: float = 1


class _Settings(BaseModel):
    title: str
    retries: int = 3
    note: str | None = "empty"
    parent: str | None = None
    density: Density = Density.COMFORTABLE
    densities: list[Density | None] = [Density.COMPACT, None]
    theme: Theme = Theme(name="dark")
    themes: list[Theme] = [Theme()]
    labels: dict[str, str] = {"team": "core"}
    tags: list[str] = Field(default=[], alias="tagList")
    owner: UUID = UUID(int=1)


class Settings(_Settings):
    pass


class SettingsEvent(_Settings):
    pass


class SocketSettings(_Settings):
    pass


class Sealed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = "sealed"


class SocketSealed(Sealed):
    pass


class Ping(BaseModel):
    type: Literal["ping"] = "ping"
    value: int = 1


class Pong(BaseModel):
    type: Literal["pong"] = "pong"


class SocketPing(Ping):
    pass


class SocketPong(Pong):
    pass


class Envelope(BaseModel):
    message: Annotated[Ping | Pong, Field(discriminator="type")]


router = Router(requires=public, namespace="settings")


@router.put("/settings", response_model_exclude_unset=True)
async def save(settings: Settings) -> Settings:
    return settings


@router.put("/sealed", response_model_exclude_unset=True)
async def seal(sealed: Sealed) -> Sealed:
    return sealed


@router.get("/settings/events", response_class=EventSourceResponse)
async def events() -> AsyncIterator[SettingsEvent]:
    yield SettingsEvent(title="event", tagList=[])


@router.ws.method()
async def received(
    settings: SocketSettings, sealed: SocketSealed, limit: int = 5
) -> dict[str, list[str]]:
    return {
        "settings": sorted(settings.model_fields_set),
        "sealed": sorted(sealed.model_fields_set),
        "limit": [str(limit)],
    }


@router.ws.method()
async def read() -> SocketSettings:
    return SocketSettings(title="socket", tagList=[])


@router.put("/message")
async def echo(envelope: Envelope) -> list[str]:
    return sorted(envelope.message.model_fields_set)


@router.post("/message/events", response_class=EventSourceResponse)
async def replay(envelope: Envelope) -> AsyncIterator[list[str]]:
    yield sorted(envelope.message.model_fields_set)


@router.ws.method()
async def notify(
    message: Annotated[SocketPing | SocketPong, Field(discriminator="type")],
) -> list[str]:
    return sorted(message.model_fields_set)


@router.get(
    "/export",
    response_class=StreamingResponse,
    responses={200: {"content": {"application/octet-stream": {}}}},
)
async def export() -> StreamingResponse:
    return StreamingResponse(iter([b"data"]), media_type="application/octet-stream")


app = Composition(
    websocket=WebSocket(requires=public),
    features=[Feature(name="settings", routers=[router])],
).build(FastAPI())
