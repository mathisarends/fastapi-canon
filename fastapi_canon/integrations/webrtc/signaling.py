from __future__ import annotations

import asyncio
from collections.abc import Sequence
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from fastapi import WebSocket, WebSocketDisconnect, WebSocketException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    ValidationError,
    model_serializer,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from .negotiation import MAX_CANDIDATES, Negotiation
from .peer import (
    Answer,
    ConnectionState,
    IceCandidate,
    IceComplete,
    Offer,
    Peer,
    PeerEvent,
    Signal,
)

_MAX_BYTES = 128 * 1024
_SIGNAL_ADAPTER = TypeAdapter(Signal)
SUBPROTOCOL = "canon.webrtc.v1"


type Offerer = Literal["peer", "browser"]
type Direction = Literal["inactive", "sendonly", "recvonly", "sendrecv"]


def _without_default(schema: dict[str, Any]) -> None:
    schema.pop("default", None)


class IceServer(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    urls: str | tuple[str, ...] = Field(min_length=1)
    username: str | SkipJsonSchema[None] = Field(
        default=None, json_schema_extra=_without_default
    )
    credential: str | SkipJsonSchema[None] = Field(
        default=None, repr=False, json_schema_extra=_without_default
    )

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler: SerializerFunctionWrapHandler):  # type: ignore[no-untyped-def]  # A return annotation would replace the JSON Schema.
        return {
            name: value for name, value in handler(self).items() if value is not None
        }

    @model_validator(mode="after")
    def validate_servers(self) -> Self:
        urls = (self.urls,) if isinstance(self.urls, str) else self.urls
        for url in urls:
            scheme, _, address = url.partition(":")
            if scheme not in ("stun", "stuns", "turn", "turns") or not address:
                raise ValueError("Expected a STUN or TURN URI")
            if scheme in ("turn", "turns") and not (self.username and self.credential):
                raise ValueError("TURN requires username and credential")
        return self


class _Frame(StrEnum):
    SESSION = "session"
    STATE = "state"


class Hello(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True, populate_by_name=True)
    type: Literal[_Frame.SESSION] = _Frame.SESSION
    offerer: Offerer
    renegotiation: bool = Field(default=False, strict=True)
    audio: Direction
    video: Direction
    ice_servers: Sequence[IceServer] = Field(
        validation_alias="iceServers", serialization_alias="iceServers"
    )


class State(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    type: Literal[_Frame.STATE] = _Frame.STATE
    state: ConnectionState


type ServerMessage = Annotated[
    Offer | Answer | IceCandidate | IceComplete | State, Field(discriminator="type")
]


def encode(message: Hello | Signal | State) -> str:
    return message.model_dump_json(by_alias=True, exclude_none=True)


class ExchangeSignals:
    def __init__(
        self,
        socket: WebSocket,
        peer: Peer,
        hello: Hello,
        deadline: asyncio.Timeout,
        timeout_seconds: float,
    ) -> None:
        self._socket = socket
        self._peer = peer
        self._timeout_seconds = timeout_seconds
        self._incoming = asyncio.Queue[Signal](maxsize=MAX_CANDIDATES + 1)
        self._negotiation = Negotiation(
            deadline,
            timeout_seconds,
            browser_offers=hello.offerer == "browser",
            renegotiation=hello.renegotiation,
        )

    async def __call__(self) -> None:
        tasks = (
            asyncio.create_task(self._receive()),
            asyncio.create_task(self._forward()),
            asyncio.create_task(self._events()),
        )
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.wait(tasks)
            for task in tasks:
                if not task.cancelled():
                    task.exception()

    async def _receive(self) -> None:
        while True:
            message = await self._socket.receive()
            if message["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(message["code"])
            try:
                self._incoming.put_nowait(_decode(message.get("text")))
            except asyncio.QueueFull:
                raise WebSocketException(1008, "candidate_limit") from None

    async def _forward(self) -> None:
        while True:
            signal = await self._incoming.get()
            await self._deliver(signal, from_browser=True)

    async def _events(self) -> None:
        events = self._peer.events()
        try:
            async for event in events:
                await self._deliver(event, from_browser=False)
                if event is ConnectionState.CLOSED:
                    return
        finally:
            close = getattr(events, "aclose", None)
            if close is not None:
                await close()

    async def _deliver(self, event: PeerEvent, *, from_browser: bool) -> None:
        deadline = asyncio.timeout(self._timeout_seconds)
        try:
            async with deadline:
                if isinstance(event, ConnectionState):
                    self._negotiation.state(event)
                    await self._socket.send_text(encode(State(state=event)))
                    if event is ConnectionState.FAILED:
                        raise WebSocketException(1011, "connection_failed")
                    return
                send = self._apply if from_browser else self._send
                for signal in self._negotiation.forward(
                    event, from_browser=from_browser
                ):
                    await send(signal)
        except TimeoutError:
            if deadline.expired():
                raise WebSocketException(1013, "connection_timeout") from None
            raise

    async def _apply(self, signal: Signal) -> None:
        match signal:
            case Offer() | Answer():
                await self._peer.set_remote_description(signal)
            case IceCandidate():
                await self._peer.add_ice_candidate(signal)
            case IceComplete():
                await self._peer.add_ice_candidate(None)

    async def _send(self, signal: Signal) -> None:
        await self._socket.send_text(encode(signal))


def _decode(text: str | None) -> Signal:
    if text is None:
        raise WebSocketException(1003, "text_required")
    if len(text.encode()) > _MAX_BYTES:
        raise WebSocketException(1009, "message_too_large")
    try:
        return _SIGNAL_ADAPTER.validate_json(text, by_alias=True, by_name=False)
    except ValidationError:
        raise WebSocketException(1002, "invalid_signal") from None
