from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Generic, Literal, Protocol, Self, cast

from pydantic import TypeAdapter, ValidationError
from pydantic_core import PydanticSerializationError
from typing_extensions import TypeVar

from ping_client.transport.contracts import Ping, Pong

from .internal import (
    WebSocketClosedError,
    WebSocketConnectError,
    WebSocketConnectionVariable,
    WebSocketFailedError,
    WebSocketOpenerError,
    WebSocketRefusedError,
    resolve_url_template,
)


class SocketName(StrEnum):
    MESSAGES_PING = "messages.ping"
    MESSAGES_SESSION = "messages.session"


type SocketMessageType = Literal["text", "binary"]
type SocketMessage = str | bytes


@dataclass(frozen=True, slots=True)
class SocketProtocol:
    """Declared protocol metadata; this alone does not enable message validation."""

    name: str
    encoding: str = "json"
    version: str | None = None
    schemas: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SocketEndpoint:
    name: SocketName
    url: str
    message_types: tuple[SocketMessageType, ...] = ("text", "binary")
    subprotocols: tuple[str, ...] = ()
    protocol: SocketProtocol | None = None


@dataclass(frozen=True, slots=True)
class SocketInfo:
    """One declared socket, before its variables are filled in."""

    name: SocketName
    url: str
    message_types: tuple[SocketMessageType, ...] = ("text", "binary")
    subprotocols: tuple[str, ...] = ()
    variables: Mapping[str, WebSocketConnectionVariable] = field(default_factory=dict)
    protocol: SocketProtocol | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "variables", MappingProxyType(dict(self.variables)))


def resolve_socket_endpoint(
    socket: SocketInfo,
    connected: Mapping[str, object] | None = None,
    values: Mapping[str, object] | None = None,
    query: Mapping[str, object] | None = None,
) -> SocketEndpoint:
    """Fill a socket URL from the call's values, then the client's connect values."""
    supplied = {
        **{
            name: value
            for name, value in (connected or {}).items()
            if name in socket.variables
        },
        **{name: value for name, value in (values or {}).items() if value is not None},
    }
    return SocketEndpoint(
        name=socket.name,
        url=resolve_url_template(
            f"socket {socket.name.value!r}",
            socket.url,
            socket.variables,
            supplied,
            query=query,
        ),
        message_types=socket.message_types,
        subprotocols=socket.subprotocols,
        protocol=socket.protocol,
    )


class SocketTransport(Protocol):
    """Receives ``WebSocketClosedError`` once the server closed the socket normally."""

    async def receive(self) -> SocketMessage: ...

    async def send(self, message: SocketMessage) -> None: ...

    async def aclose(self) -> None: ...


type SocketOpener = Callable[[SocketEndpoint], Awaitable[SocketTransport]]


_IncomingT = TypeVar("_IncomingT", default=SocketMessage)
_OutgoingT = TypeVar("_OutgoingT", default=str | bytes | bytearray | memoryview)


class Socket(Generic[_IncomingT, _OutgoingT]):
    """Sends and receives messages, optionally decoded as typed JSON."""

    def __init__(self, transport: SocketTransport, endpoint: SocketEndpoint) -> None:
        self._transport = transport
        self.endpoint = endpoint

    async def receive(self) -> _IncomingT:
        message = await self._transport.receive()
        adapter = _RECEIVE_ADAPTERS.get(self.endpoint.name)
        if adapter is None:
            return cast(_IncomingT, message)
        try:
            if not isinstance(message, str):
                raise ValueError("Typed sockets require text messages")
            return cast(_IncomingT, adapter.validate_json(message, strict=True))
        except (ValidationError, ValueError):
            await self.aclose()
            raise ValueError("Invalid incoming socket message") from None

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> _IncomingT:
        try:
            return await self.receive()
        except WebSocketClosedError:
            raise StopAsyncIteration from None

    async def send(self, message: _OutgoingT) -> None:
        """Send one message, encoding typed payloads as JSON text."""
        adapter = _SEND_ADAPTERS.get(self.endpoint.name)
        if adapter is not None:
            try:
                encoded = adapter.dump_json(
                    message, by_alias=True, exclude_unset=True, warnings="error"
                )
                adapter.validate_json(encoded, strict=True)
            except (ValidationError, PydanticSerializationError):
                raise ValueError("Invalid outgoing socket message") from None
            await self._transport.send(encoded.decode())
            return
        frame: Any = message
        if isinstance(frame, str):
            message_type: SocketMessageType = "text"
        elif isinstance(frame, bytes | bytearray | memoryview):
            message_type = "binary"
            frame = bytes(frame)
        else:
            raise TypeError("Socket.send() expects str or bytes")
        if message_type not in self.endpoint.message_types:
            raise TypeError(
                f"The socket {self.endpoint.name.value!r} does not accept "
                f"{message_type} messages"
            )
        await self._transport.send(frame)

    async def aclose(self) -> None:
        await self._transport.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()


@asynccontextmanager
async def open_socket(
    endpoint: SocketEndpoint, opener: SocketOpener | None
) -> AsyncGenerator[Socket[Any, Any], None]:
    """Open a socket for one ``async with`` block and close it when it ends."""
    if opener is None:
        raise WebSocketOpenerError(
            "No socket opener configured; pass socket_opener=..."
        )
    async with Socket(await opener(endpoint), endpoint) as socket:
        yield socket


class SocketConnection(Protocol):
    async def recv(self) -> str | bytes: ...

    async def send(self, message: str | bytes) -> None: ...

    async def close(self) -> None: ...


class SocketConnectionFactory(Protocol):
    def __call__(
        self,
        url: str,
        /,
        *,
        subprotocols: list[str] | None,
        additional_headers: Mapping[str, str] | None,
    ) -> Awaitable[SocketConnection]: ...


class SocketConnectionStream:
    def __init__(self, socket: SocketConnection) -> None:
        self._socket = socket
        self._closed = False

    @classmethod
    async def open(
        cls,
        endpoint: SocketEndpoint,
        *,
        headers: Mapping[str, str] | None = None,
        socket_factory: SocketConnectionFactory | None = None,
    ) -> Self:
        if socket_factory is None:
            try:
                from websockets.asyncio.client import connect
                from websockets.typing import Subprotocol
            except ImportError as error:
                raise WebSocketConnectError(
                    "Generated WebSocket clients require the 'websockets' package",
                    permanent=True,
                ) from error

            async def connect_socket(
                url: str,
                /,
                *,
                subprotocols: list[str] | None,
                additional_headers: Mapping[str, str] | None,
            ) -> SocketConnection:
                return await connect(
                    url,
                    subprotocols=(
                        [Subprotocol(value) for value in subprotocols]
                        if subprotocols is not None
                        else None
                    ),
                    additional_headers=additional_headers,
                )

            socket_factory = connect_socket
        try:
            socket = await socket_factory(
                endpoint.url,
                subprotocols=list(endpoint.subprotocols) or None,
                additional_headers=headers,
            )
        except WebSocketConnectError:
            raise
        except Exception as error:
            raise WebSocketConnectError.from_exception(error) from error
        return cls(socket)

    async def receive(self) -> SocketMessage:
        if self._closed:
            raise WebSocketClosedError("The socket is closed")
        try:
            return await self._socket.recv()
        except Exception as error:
            self._raise_closed(error)
            raise

    async def send(self, message: SocketMessage) -> None:
        if self._closed:
            raise WebSocketClosedError("The socket is closed")
        try:
            await self._socket.send(message)
        except Exception as error:
            self._raise_closed(error)
            raise

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._socket.close()

    def _raise_closed(self, error: Exception) -> None:
        try:
            from websockets.exceptions import ConnectionClosed, ConnectionClosedOK
        except ImportError:
            return
        if not isinstance(error, ConnectionClosed):
            return
        self._closed = True
        if isinstance(error, ConnectionClosedOK):
            raise WebSocketClosedError("The server closed the socket") from None
        close = error.rcvd
        code = 1006 if close is None else close.code
        reason = "" if close is None else close.reason
        failure = WebSocketRefusedError if code == 1008 else WebSocketFailedError
        raise failure(code, reason) from error


SOCKETS: Mapping[SocketName, SocketInfo] = {
    SocketName.MESSAGES_PING: SocketInfo(
        name=SocketName.MESSAGES_PING,
        url="{baseUrl}/messages/ping",
        message_types=("text",),
        variables={
            "baseUrl": WebSocketConnectionVariable(
                default="{baseUrl}",
            ),
        },
    ),
    SocketName.MESSAGES_SESSION: SocketInfo(
        name=SocketName.MESSAGES_SESSION,
        url="{baseUrl}/messages/session",
        message_types=("text",),
        variables={
            "baseUrl": WebSocketConnectionVariable(
                default="{baseUrl}",
            ),
        },
    ),
}


_RECEIVE_ADAPTERS: Mapping[SocketName, TypeAdapter[Any]] = {
    SocketName.MESSAGES_PING: TypeAdapter(Pong),
    SocketName.MESSAGES_SESSION: TypeAdapter(Pong),
}
_SEND_ADAPTERS: Mapping[SocketName, TypeAdapter[Any]] = {
    SocketName.MESSAGES_PING: TypeAdapter(Ping),
    SocketName.MESSAGES_SESSION: TypeAdapter(Ping),
}
