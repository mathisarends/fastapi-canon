import asyncio
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Generic, Self, TypeGuard, cast

from pydantic import ValidationError
from pydantic_core import PydanticSerializationError
from typing_extensions import TypeVar

from .activity import (
    NotifyActivity,
    notify_activity,
)
from .connection import (
    Connection,
    ConnectionClose,
    Disconnect,
    Limits,
    WebSocketConnection,
)
from .errors import ProtocolDefinitionError
from .socket_messages import SocketMessages


class MessageType(StrEnum):
    TEXT = "text"
    BINARY = "binary"


type SocketMessage = str | bytes

_IncomingT = TypeVar("_IncomingT", default=SocketMessage)
_OutgoingT = TypeVar("_OutgoingT", default=str | bytes | bytearray | memoryview)

_TOKEN = re.compile(r"[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*")


@dataclass(frozen=True, slots=True)
class SocketProtocol:
    name: str
    version: str | None = None
    encoding: str = "json"
    schemas: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _check_protocol_names(self.name, self.version, self.encoding)
        object.__setattr__(self, "schemas", _protocol_schemas(self.schemas))


def _check_protocol_names(name: object, version: object, encoding: object) -> None:
    if not _is_token(name):
        raise ProtocolDefinitionError(
            "Socket protocol names are lowercase tokens such as 'cdp' or 'graphql-ws'"
        )
    if version is not None and (
        not isinstance(version, str) or not version or version != version.strip()
    ):
        raise ProtocolDefinitionError("Socket protocol versions are non-empty strings")
    if not _is_token(encoding):
        raise ProtocolDefinitionError(
            "Socket protocol encodings are lowercase tokens such as 'json'"
        )


def _is_token(value: object) -> bool:
    return isinstance(value, str) and _TOKEN.fullmatch(value) is not None


def _is_uri_reference(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value) and value.split() == [value]


def _protocol_schemas(schemas: Iterable[object]) -> tuple[str, ...]:
    if isinstance(schemas, str) or not isinstance(schemas, Iterable):
        raise TypeError("Socket protocol schemas must be a sequence of strings")
    values = tuple(schemas)
    uris = tuple(value for value in values if _is_uri_reference(value))
    if len(uris) != len(values):
        raise ProtocolDefinitionError(
            "Socket protocol schemas must be URI references without whitespace"
        )
    if len(set(uris)) != len(uris):
        raise ProtocolDefinitionError("Socket protocol schemas must be distinct")
    return uris


# smelt: ignore-next[typing/prefer-inline-type-parameters] -- defaults need Python 3.13
class Socket(Generic[_IncomingT, _OutgoingT]):
    __slots__ = (
        "_activity",
        "_connection",
        "_disconnected",
        "_lock",
        "_message_contract",
        "_messages",
        "_protocol",
        "_queue",
        "_request_close",
        "_send_timeout_seconds",
        "_socket",
    )

    _socket: WebSocketConnection
    _connection: Connection
    _messages: tuple[MessageType, ...]
    _protocol: SocketProtocol | None
    _message_contract: SocketMessages | None
    _activity: NotifyActivity | None
    _send_timeout_seconds: float | None
    _queue: asyncio.Queue[_IncomingT]
    _request_close: Callable[[ConnectionClose, str], None]
    _disconnected: Callable[[Disconnect], None]
    _lock: asyncio.Lock

    def __init__(self) -> None:
        raise TypeError("Socket instances are created by fastapi_canon.websockets")

    @classmethod
    def create(
        cls,
        socket: WebSocketConnection,
        connection: Connection,
        messages: tuple[MessageType, ...],
        *,
        protocol: SocketProtocol | None,
        message_contract: SocketMessages | None,
        limits: Limits,
        activity: NotifyActivity | None,
        request_close: Callable[[ConnectionClose, str], None],
        disconnected: Callable[[Disconnect], None],
    ) -> Self:
        self = cls.__new__(cls)
        self._socket = socket
        self._connection = connection
        self._messages = messages
        self._protocol = protocol
        self._message_contract = message_contract
        self._activity = activity
        self._send_timeout_seconds = limits.send_timeout_seconds
        self._queue = asyncio.Queue[_IncomingT](limits.max_queue_size)
        self._lock = asyncio.Lock()
        self._request_close = request_close
        self._disconnected = disconnected
        return self

    @property
    def messages(self) -> tuple[MessageType, ...]:
        return self._messages

    @property
    def protocol(self) -> SocketProtocol | None:
        return self._protocol

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> _IncomingT:
        try:
            return await self.receive()
        except Disconnect:
            raise StopAsyncIteration from None

    @property
    def closed(self) -> bool:
        return self._connection.closed or self._connection.close_code is not None

    async def receive(self) -> _IncomingT:
        if self.closed and self._queue.empty():
            raise Disconnect(
                self._connection.close_code or ConnectionClose.NORMAL,
                self._connection.close_reason,
            )
        return await self._queue.get()

    async def send(self, message: _OutgoingT) -> None:
        frame: Any = message
        if self._message_contract is not None:
            try:
                frame = self._message_contract.send(message)
            except (ValidationError, PydanticSerializationError):
                self._request_close(
                    ConnectionClose.INTERNAL_ERROR, "Invalid outgoing socket message"
                )
                raise Disconnect(
                    ConnectionClose.INTERNAL_ERROR, "Invalid outgoing socket message"
                ) from None
        match frame:
            case str():
                message_type = MessageType.TEXT
            case bytes() | bytearray() | memoryview():
                message_type = MessageType.BINARY
            case _:
                raise TypeError("Socket.send() expects str or bytes")
        if message_type not in self._messages:
            raise TypeError(f"This socket does not send {message_type} messages")
        async with self._lock:
            if self.closed:
                raise Disconnect(reason="The socket is closed")
            try:
                async with asyncio.timeout(self._send_timeout_seconds):
                    if isinstance(frame, str):
                        await self._socket.send(frame)
                        size = len(frame.encode())
                    else:
                        data = bytes(frame)
                        await self._socket.send_bytes(data)
                        size = len(data)
            except Disconnect as error:
                self._disconnected(error)
                raise
            except TimeoutError:
                self._request_close(ConnectionClose.POLICY_VIOLATION, "Client too slow")
                await notify_activity(
                    self._activity, "slow_consumer_closed", self._connection
                )
                raise Disconnect(
                    ConnectionClose.POLICY_VIOLATION, "Client too slow"
                ) from None
        await notify_activity(
            self._activity, "stream_frame_sent", self._connection, size
        )

    async def close(
        self,
        close: ConnectionClose = ConnectionClose.NORMAL,
        *,
        reason: str = "",
    ) -> None:
        await self._connection.close(close, reason=reason)

    async def enqueue(self, message: SocketMessage) -> bool:
        value: Any = message
        if self._message_contract is not None:
            try:
                value = self._message_contract.receive(message)
            except ValidationError:
                self._request_close(
                    ConnectionClose.PROTOCOL_ERROR, "Invalid incoming socket message"
                )
                return False
        await self._queue.put(cast(_IncomingT, value))
        return True


class TextSocket(Socket[str, str]):
    __slots__ = ()


class BinarySocket(Socket[bytes, bytes | bytearray | memoryview]):
    __slots__ = ()
