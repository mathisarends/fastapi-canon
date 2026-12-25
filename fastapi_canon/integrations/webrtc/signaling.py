from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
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
from starlette.websockets import WebSocketState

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
_MAX_CANDIDATES = 256
_SIGNAL_ADAPTER = TypeAdapter(Signal)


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


async def serve(
    socket: WebSocket,
    peer: Peer,
    hello: Hello,
    *,
    connect_by: float,
    timeout_seconds: float,
    expires_at: float | None,
) -> None:
    expiry = asyncio.timeout_at(expires_at)
    deadline = asyncio.timeout_at(connect_by)
    try:
        async with expiry, deadline:
            await socket.send_text(encode(hello))
            exchange = _ExchangeSignals(
                socket, peer, hello.offerer, deadline, timeout_seconds
            )
            await exchange()
    except WebSocketDisconnect:
        await _close(socket, 1011, "peer_failure")
    except TimeoutError:
        if expiry.expired():
            await _close(socket, 1008, "credentials_expired")
        elif deadline.expired():
            await _close(socket, 1013, "connection_timeout")
        else:
            await _close(socket, 1011, "peer_failure")
            raise
    except WebSocketException as error:
        await _close(socket, error.code, error.reason)
    except Exception:
        await _close(socket, 1011, "peer_failure")
        raise
    else:
        await _close(socket)


def encode(message: Hello | Signal | State) -> str:
    return message.model_dump_json(by_alias=True, exclude_none=True)


class _ExchangeSignals:
    def __init__(
        self,
        socket: WebSocket,
        peer: Peer,
        offerer: Offerer,
        deadline: asyncio.Timeout,
        timeout_seconds: float,
    ) -> None:
        self._socket = socket
        self._peer = peer
        self._deadline = deadline
        self._timeout_seconds = timeout_seconds
        self._incoming = asyncio.Queue[Signal](maxsize=_MAX_CANDIDATES + 1)
        self._browser = _ForwardSignals(self._apply, offers=offerer == "browser")
        self._backend = _ForwardSignals(self._send, offers=offerer == "peer")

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
            async with asyncio.timeout(self._timeout_seconds):
                await self._browser(signal, self._backend)

    async def _events(self) -> None:
        events = self._peer.events()
        try:
            async for event in events:
                await self._deliver(event)
                if event is ConnectionState.CLOSED:
                    return
        finally:
            close = getattr(events, "aclose", None)
            if close is not None:
                await close()

    async def _deliver(self, event: PeerEvent) -> None:
        try:
            async with asyncio.timeout(self._timeout_seconds):
                if isinstance(event, ConnectionState):
                    await self._state(event)
                else:
                    await self._backend(event, self._browser)
        except TimeoutError:
            raise WebSocketException(1013, "connection_timeout") from None

    async def _state(self, state: ConnectionState) -> None:
        if state is ConnectionState.CONNECTED:
            if not self._browser.described or not self._backend.described:
                raise WebSocketException(1011, "premature_connection")
            self._deadline.reschedule(None)
        elif state is ConnectionState.DISCONNECTED and self._deadline.when() is None:
            self._deadline.reschedule(
                asyncio.get_running_loop().time() + self._timeout_seconds
            )
        await self._socket.send_text(encode(State(state=state)))
        if state is ConnectionState.FAILED:
            raise WebSocketException(1011, "connection_failed")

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


class _ForwardSignals:
    def __init__(
        self, send: Callable[[Signal], Awaitable[None]], *, offers: bool
    ) -> None:
        self._offers = offers
        self._send = send
        self.described = False
        self._ended = False
        self._count = 0
        self._pending: list[IceCandidate | IceComplete] = []

    async def __call__(self, signal: Signal, other: _ForwardSignals) -> None:
        if isinstance(signal, (Offer, Answer)):
            if self.described or self._offers != isinstance(signal, Offer):
                raise WebSocketException(1002, "unexpected_description")
            if isinstance(signal, Answer) and not other.described:
                raise WebSocketException(1002, "answer_before_offer")
            self.described = True
            await self._send(signal)
            for candidate in self._pending:
                await self._send(candidate)
            self._pending.clear()
            return
        if self._ended:
            raise WebSocketException(1002, "ice_complete")
        self._ended = isinstance(signal, IceComplete)
        self._count += 1
        if self._count > _MAX_CANDIDATES:
            raise WebSocketException(1008, "candidate_limit")
        if self.described:
            await self._send(signal)
        else:
            self._pending.append(signal)


async def _close(
    socket: WebSocket, code: int = 1000, reason: str | None = None
) -> None:
    if socket.client_state is socket.application_state is WebSocketState.CONNECTED:
        with suppress(WebSocketDisconnect):
            await socket.close(code, reason)


def _decode(text: str | None) -> Signal:
    if text is None:
        raise WebSocketException(1003, "text_required")
    if len(text.encode()) > _MAX_BYTES:
        raise WebSocketException(1009, "message_too_large")
    try:
        return _SIGNAL_ADAPTER.validate_json(text, by_alias=True, by_name=False)
    except ValidationError:
        raise WebSocketException(1002, "invalid_signal") from None
