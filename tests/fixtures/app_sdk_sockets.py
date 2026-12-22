from collections.abc import AsyncIterator

from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Inject, Router
from fastapi_canon.websockets import Socket, SocketProtocol

router = Router(namespace="sessions")


@router.socket(
    "/sessions/{room}", protocol=SocketProtocol(name="demo"), subprotocol="demo.v1"
)
async def chat(room: str, socket: Inject[Socket]) -> None:
    await socket.send(room)
    async for message in socket:
        await socket.send(message)


sessions = Feature(name="sessions", routers=[router])
app = Composition(features=[sessions]).build(FastAPI())


stream = Router(namespace="screen")


@stream.stream("/snapshots/{room}")
async def snapshots(room: str) -> AsyncIterator[bytes]:
    yield room.encode()


screen = Feature(name="screen", routers=[stream])
mixed = Composition(features=[sessions, screen]).build(FastAPI())
