from collections.abc import AsyncIterator, Awaitable, Callable, Generator
from contextlib import contextmanager
from typing import TypeGuard

from fastapi import WebSocketException
from pydantic import ConfigDict, TypeAdapter

from .peer import (
    Answer,
    ConnectionState,
    IceCandidate,
    IceComplete,
    Offer,
    PeerEvent,
)
from .signaling import Hello, IceServer, ServerMessage, State, encode

type _Send = Callable[[str], Awaitable[object]]
type _Receive = Callable[[], Awaitable[str | bytes]]
_MESSAGE_ADAPTER: TypeAdapter[ServerMessage] = TypeAdapter(
    ServerMessage, config=ConfigDict(hide_input_in_errors=True)
)
_FINAL = (ConnectionState.CLOSED, ConnectionState.FAILED)
_NORMAL_CLOSES = (1000, 1001, 1005)
_LOST_CONNECTIONS = (1006, 1015)


class SignalingPeer:
    def __init__(self, hello: Hello, send: _Send, receive: _Receive) -> None:
        self.ice_servers: tuple[IceServer, ...] = tuple(hello.ice_servers)
        self.offerer = hello.offerer
        self.renegotiation = hello.renegotiation
        self.audio = hello.audio
        self.video = hello.video
        self.close_code: int | None = None
        self.close_reason: str | None = None
        self._send = send
        self._receive = receive

    async def set_remote_description(self, description: Offer | Answer) -> None:
        with _closing(self):
            await self._send(encode(description))

    async def add_ice_candidate(self, candidate: IceCandidate | None) -> None:
        signal = IceComplete() if candidate is None else candidate
        with _closing(self):
            await self._send(encode(signal))

    async def events(self) -> AsyncIterator[PeerEvent]:
        with _closing(self):
            while True:
                text = await self._receive()
                message = _MESSAGE_ADAPTER.validate_json(text)
                event = message.state if isinstance(message, State) else message
                yield event
                if event in _FINAL:
                    return


async def signaling_peer(*, send: _Send, receive: _Receive) -> SignalingPeer:
    with _closing():
        greeting = await receive()
        return SignalingPeer(Hello.model_validate_json(greeting), send, receive)
    raise WebSocketException(1011, "peer_failure")


@contextmanager
def _closing(peer: SignalingPeer | None = None) -> Generator[None]:
    try:
        yield
    except Exception as error:
        close = getattr(error, "rcvd", error)
        code = getattr(close, "raw_close_code", getattr(close, "code", None))
        if not _is_close_code(code):
            raise
        reason = getattr(close, "reason", None) or ""
        if peer is not None:
            peer.close_code = code
            peer.close_reason = reason
        if code in _NORMAL_CLOSES:
            return
        raise WebSocketException(code, reason) from error


def _is_close_code(code: object) -> TypeGuard[int]:
    return (
        isinstance(code, int) and 1000 <= code < 5000 and code not in _LOST_CONNECTIONS
    )
