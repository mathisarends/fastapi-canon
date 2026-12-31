import json
from collections.abc import Callable

from fastapi import FastAPI

from fastapi_canon import (
    Application,
    Feature,
    Inject,
    Router,
    WebSocket,
)
from fastapi_canon.websockets import SocketProtocol, TextSocket

CALC = SocketProtocol(name="calc", version="1")

OPERATIONS: dict[str, Callable[[float, float], float]] = {
    "add": lambda a, b: a + b,
    "multiply": lambda a, b: a * b,
}

router = Router(
    prefix="/calculator",
    namespace="calculator",
    websocket=WebSocket("/ws", name="websocket"),
)


@router.ws.method(summary="List the operations the calc protocol supports.")
async def operations() -> list[str]:
    return sorted(OPERATIONS)


@router.socket(
    "/session",
    protocol=CALC,
    summary="Evaluate calc commands.",
    name="session",
)
async def session(socket: Inject[TextSocket]) -> None:
    async for message in socket:
        command = json.loads(message)
        operation = OPERATIONS.get(command["method"])
        if operation is None:
            reply = {"id": command["id"], "error": f"Unknown {command['method']!r}"}
        else:
            reply = {"id": command["id"], "result": operation(*command["params"])}
        await socket.send(json.dumps(reply))


app = Application(features=[Feature(name="calculator", routers=[router])]).build(
    FastAPI(title="Calculator")
)
