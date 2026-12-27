from collections.abc import Awaitable, Callable

import pytest
from fastapi import WebSocketException
from pydantic import ValidationError
from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK
from websockets.frames import Close

from fastapi_canon.integrations.webrtc import Answer, signaling_peer

_GREETING = (
    '{"type":"session","offerer":"peer","audio":"inactive","video":"sendonly",'
    '"iceServers":[]}'
)


_ENDED = ConnectionClosedOK(Close(1000, ""), Close(1000, ""), rcvd_then_sent=True)
_REFUSED = ConnectionClosedError(Close(1009, "message_too_large"), None)
_LOST = ConnectionClosedError(None, None)


def _receiver(*messages: str | Exception) -> Callable[[], Awaitable[str]]:
    pending = iter(messages)

    async def receive() -> str:
        message = next(pending)
        if isinstance(message, Exception):
            raise message
        return message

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


async def test_lost_connection_keeps_the_transport_error() -> None:
    peer = await signaling_peer(send=_send, receive=_receiver(_GREETING, _LOST))
    with pytest.raises(ConnectionClosedError) as lost:
        await anext(peer.events())
    assert lost.value is _LOST


async def test_signal_after_a_normal_end_leaves_the_end_to_events() -> None:
    attempts: list[str] = []

    async def send(message: str) -> None:
        attempts.append(message)
        raise _ENDED

    peer = await signaling_peer(send=send, receive=_receiver(_GREETING, _ENDED))
    await peer.set_remote_description(Answer(sdp="late"))
    assert attempts == ['{"type":"answer","sdp":"late"}']
    assert [event async for event in peer.events()] == []
    assert (peer.close_code, peer.close_reason) == (1000, "")


async def test_signal_after_a_refusal_carries_code_and_reason() -> None:
    async def send(message: str) -> None:
        raise _REFUSED

    peer = await signaling_peer(send=send, receive=_receiver(_GREETING))
    with pytest.raises(WebSocketException) as refused:
        await peer.add_ice_candidate(None)
    assert (refused.value.code, refused.value.reason) == (1009, "message_too_large")
    assert (peer.close_code, peer.close_reason) == (1009, "message_too_large")


@pytest.mark.parametrize(
    ("close", "code", "reason"),
    [(_ENDED, 1011, "peer_failure"), (_REFUSED, 1009, "message_too_large")],
)
async def test_upstream_closing_before_the_greeting_is_a_failure(
    close: Exception, code: int, reason: str
) -> None:
    with pytest.raises(WebSocketException) as failed:
        await signaling_peer(send=_send, receive=_receiver(close))
    assert (failed.value.code, failed.value.reason) == (code, reason)
