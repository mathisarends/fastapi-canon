from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_canon import Application, Feature, Router
from fastapi_canon.websockets import ConnectionScope, Middleware
from fastapi_canon.websockets.endpoints import route_name


class _Served(Middleware):
    def __init__(self) -> None:
        self.names: list[str] = []

    @asynccontextmanager
    async def connection(self, scope: ConnectionScope) -> AsyncGenerator[None]:
        self.names.append(route_name(scope.endpoint))
        yield


def test_sockets_and_binary_streams_are_served_under_their_inherited_names() -> None:
    served = _Served()
    media = Router(namespace="media")

    @media.socket("/echo", middleware=[served])
    async def echo(message: str) -> str:
        return message

    @media.stream("/frames", middleware=[served])
    async def frames() -> AsyncIterator[bytes]:
        yield b"frame"

    rooms = Router(prefix="/rooms", namespace="rooms", include=[media])
    app = Application(features=[Feature(name="rooms", routers=[rooms])]).build(
        FastAPI()
    )

    with TestClient(app) as client:
        with client.websocket_connect("/rooms/echo") as socket:
            socket.send_json("hello")
            assert socket.receive_json() == "hello"
        with client.websocket_connect("/rooms/frames") as socket:
            assert socket.receive_bytes() == b"frame"

    assert served.names == ["rooms.media.echo", "rooms.media.frames"]
