from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict

from fastapi_canon import (
    Composition,
    Feature,
    Inject,
    Router,
    WebSocket,
    public,
)
from fastapi_canon.websockets import Socket


class Ping(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["ping"] = "ping"
    value: int


class Pong(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["pong"] = "pong"
    value: int


router = Router(
    requires=public,
    namespace="messages",
    websocket=WebSocket("/ws", name="websocket"),
)
type PingSocket = Socket[Ping, Pong]


@router.ws.method(requires=public)
async def health() -> bool:
    return True


@router.socket("/messages/ping")
async def ping(message: Ping) -> Pong:
    return Pong(value=message.value + 1)


@router.socket("/messages/session")
async def session(socket: Inject[PingSocket]) -> None:
    await socket.send(Pong(value=0))
    async for message in socket:
        await socket.send(Pong(value=message.value))
        await socket.send(Pong(value=message.value + 1))


app = Composition(features=[Feature(name="messages", routers=[router])]).build(
    FastAPI(title="Typed Socket")
)
