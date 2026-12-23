from collections.abc import AsyncIterator, Awaitable, Callable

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


class SignalingPeer:
    def __init__(self, hello: Hello, send: _Send, receive: _Receive) -> None:
        self.ice_servers: tuple[IceServer, ...] = tuple(hello.ice_servers)
        self._send = send
        self._receive = receive

    async def set_remote_description(self, description: Offer | Answer) -> None:
        await self._send(encode(description))

    async def add_ice_candidate(self, candidate: IceCandidate | None) -> None:
        await self._send(encode(IceComplete() if candidate is None else candidate))

    async def events(self) -> AsyncIterator[PeerEvent]:
        while True:
            text = await self._receive()
            message = _MESSAGE_ADAPTER.validate_json(text)
            event = message.state if isinstance(message, State) else message
            yield event
            if event in _FINAL:
                return


async def signaling_peer(*, send: _Send, receive: _Receive) -> SignalingPeer:
    greeting = await receive()
    return SignalingPeer(Hello.model_validate_json(greeting), send, receive)
