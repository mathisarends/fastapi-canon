from typing import Literal

from fastapi_canon import Inject
from fastapi_canon.websockets import Socket
from fastapi_canon.websockets.namespace import WebSocketNamespace
from pydantic import BaseModel, ConfigDict, Field

from tests.fixtures.websocket_calls import socket_of


class Ping(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["ping"] = "ping"
    value: int = Field(ge=0)


class Pong(BaseModel):
    type: Literal["pong"] = "pong"
    value: int


class Ready(BaseModel):
    type: Literal["ready"] = "ready"


type Output = Pong | Ready
type SessionSocket = Socket[Ping, Output]

channel = WebSocketNamespace("sessions")


@socket_of(channel)
async def session(socket: Inject[SessionSocket]) -> None:
    await socket.send(Ready())
    async for message in socket:
        await socket.send(Pong(value=message.value))
        await socket.send(Pong(value=message.value + 1))
