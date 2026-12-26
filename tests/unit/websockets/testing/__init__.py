import pytest

from fastapi_canon.testing import WebSocketTestClient
from fastapi_canon.websockets.testing import (
    CallFailed,
    HandshakeRejected,
    InMemorySocket,
    SocketClosed,
)

__all__ = [
    "CallFailed",
    "InMemorySocket",
    "SocketClosed",
    "WebSocketTestClient",
    "refused_handshake",
]


async def refused_handshake(app, path, **options) -> HandshakeRejected:
    client = WebSocketTestClient(app, path, **options)
    with pytest.raises(HandshakeRejected) as refused:
        async with client:
            pytest.fail("The handshake was accepted")
    assert not client.socket.accepted
    return refused.value
