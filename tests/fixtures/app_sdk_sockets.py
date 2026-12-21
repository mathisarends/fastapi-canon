from fastapi import FastAPI

from fastapi_canon import Inject, Router
from fastapi_canon.websockets import Socket, SocketProtocol

router = Router(namespace="sessions")


@router.socket(
    "/sessions/{room}", protocol=SocketProtocol(name="demo"), subprotocol="demo.v1"
)
async def chat(room: str, socket: Inject[Socket]) -> None:
    await socket.send(room)
    async for message in socket:
        await socket.send(message)


app = FastAPI()
app.include_router(router)
