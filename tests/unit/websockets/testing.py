import pytest
from fastapi_canon.websockets.testing import (
    InMemorySocket,
    RpcTestClient,
    RpcTestConnectionClosed,
    RpcTestError,
    RpcTestHandshakeRejected,
    RpcTestStream,
)

__all__ = [
    "InMemorySocket",
    "RpcTestClient",
    "RpcTestConnectionClosed",
    "RpcTestError",
    "RpcTestStream",
    "refused_handshake",
]


async def refused_handshake(app, path, **options) -> RpcTestHandshakeRejected:
    client = RpcTestClient(app, path, **options)
    with pytest.raises(RpcTestHandshakeRejected) as refused:
        async with client:
            pytest.fail("The handshake was accepted")
    assert not client.socket.accepted
    return refused.value
