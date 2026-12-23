from collections.abc import Awaitable, Callable

import pytest
from pydantic import ValidationError

from fastapi_canon.integrations.webrtc import signaling_peer

_GREETING = (
    '{"type":"session","offerer":"peer","audio":"inactive","video":"sendonly",'
    '"iceServers":[]}'
)


def _receiver(*messages: str) -> Callable[[], Awaitable[str]]:
    pending = iter(messages)

    async def receive() -> str:
        return next(pending)

    return receive


async def _send(message: str) -> None:
    raise AssertionError(f"Unexpected signal: {message}")


async def test_peer_requires_the_greeting_first() -> None:
    receive = _receiver('{"type":"offer","sdp":"early"}')
    with pytest.raises(ValidationError, match="session"):
        await signaling_peer(send=_send, receive=receive)


async def test_malformed_signal_does_not_expose_the_description() -> None:
    receive = _receiver(_GREETING, '{"type":"offer","sdp":["ice-password"]}')
    peer = await signaling_peer(send=_send, receive=receive)
    with pytest.raises(ValidationError, match="valid string") as invalid:
        await anext(peer.events())
    assert "ice-password" not in str(invalid.value)
