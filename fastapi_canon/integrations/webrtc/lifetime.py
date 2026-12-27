import asyncio
from contextlib import suppress

from fastapi import WebSocket, WebSocketDisconnect, WebSocketException
from starlette.websockets import WebSocketState

from fastapi_canon.error.delivery import close_code
from fastapi_canon.error.registry import ErrorRegistry
from fastapi_canon.websockets.closing import close_reason

from .peer import Peer
from .remote import SignalingPeer
from .signaling import ExchangeSignals, Hello, encode


async def serve(
    socket: WebSocket,
    peer: Peer,
    hello: Hello,
    *,
    errors: ErrorRegistry,
    connect_by: float,
    timeout_seconds: float,
    expires_at: float | None,
) -> None:
    expiry = asyncio.timeout_at(expires_at)
    deadline = asyncio.timeout_at(connect_by)
    try:
        async with expiry, deadline:
            await socket.send_text(encode(hello))
            exchange = ExchangeSignals(
                socket, peer, hello.offerer, deadline, timeout_seconds
            )
            await exchange()
    except WebSocketDisconnect:
        await _close(socket, 1011, "peer_failure")
    except WebSocketException as error:
        await _close(socket, error.code, error.reason)
    except Exception as error:
        if expiry.expired():
            await _close(socket, 1008, "credentials_expired")
        elif deadline.expired():
            await _close(socket, 1013, "connection_timeout")
        elif declared := errors.resolve(error):
            await _close(socket, close_code(declared.status), declared.code)
        else:
            await _close(socket, 1011, "peer_failure")
            raise
    else:
        if isinstance(peer, SignalingPeer) and peer.close_code in (1000, 1001):
            await _close(socket, peer.close_code, peer.close_reason)
        else:
            await _close(socket, 1000, "")


async def _close(socket: WebSocket, code: int, reason: str | None) -> None:
    if socket.client_state is socket.application_state is WebSocketState.CONNECTED:
        with suppress(WebSocketDisconnect):
            await socket.close(code, close_reason(reason or ""))
