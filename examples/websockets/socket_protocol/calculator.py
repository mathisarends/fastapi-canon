"""A socket that speaks its own small protocol, next to a JSON-WebSocket namespace.

``calc`` is shaped like the Chrome DevTools Protocol: every command carries an
``id`` and its reply repeats it, so several commands can be in flight at once::

    -> {"id": 1, "method": "add", "params": [2, 3]}
    <- {"id": 1, "result": 5}

Canon declares the protocol for the contract; the handler sees
the raw messages. A proxy, such as one forwarding CDP to a browser, would relay
them instead of answering.
"""

import json
from collections.abc import Callable

from fastapi import FastAPI
from fastapi_canon import (
    Composition,
    Feature,
    Inject,
    Router,
    WebSocket,
    WebSocketNamespace,
)
from fastapi_canon.websockets import MessageType, Socket, SocketProtocol

CALC = SocketProtocol(name="calc", version="1")

OPERATIONS: dict[str, Callable[[float, float], float]] = {
    "add": lambda a, b: a + b,
    "multiply": lambda a, b: a * b,
}

calculator = WebSocketNamespace("calculator")


@calculator.method(summary="List the operations the calc protocol supports.")
async def operations() -> list[str]:
    return sorted(OPERATIONS)


router = Router(prefix="/calculator", namespace="calculator")
calculator_socket = WebSocket("/ws", namespaces=[calculator], name="websocket")
router.include_websocket(calculator_socket)


@router.socket(
    "/session",
    protocol=CALC,
    messages=(MessageType.TEXT,),
    summary="Evaluate calc commands.",
    name="session",
)
async def session(socket: Inject[Socket]) -> None:
    async for message in socket:
        command = json.loads(message)
        operation = OPERATIONS.get(command["method"])
        if operation is None:
            reply = {"id": command["id"], "error": f"Unknown {command['method']!r}"}
        else:
            reply = {"id": command["id"], "result": operation(*command["params"])}
        await socket.send(json.dumps(reply))


app = Composition(features=[Feature(name="calculator", routers=[router])]).build(
    FastAPI(title="Calculator")
)
