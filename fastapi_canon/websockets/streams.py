import asyncio
from enum import StrEnum
from typing import Literal, Self, cast

from pydantic import BaseModel, ConfigDict

from .activity import (
    NotifyActivity,
    notify_activity,
)
from .connection import (
    Connection,
    Disconnect,
    RpcConnectionClose,
    RpcWebSocket,
)

_END = object()


class RpcStreamDirection(StrEnum):
    SERVER_TO_CLIENT = "server-to-client"
    CLIENT_TO_SERVER = "client-to-server"
    BIDIRECTIONAL = "bidirectional"


class RpcInputMessageType(StrEnum):
    END = "end"


class RpcInputEndMessage(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        json_schema_extra={
            "description": (
                "The text message a client sends to end its input; "
                "output keeps flowing."
            )
        },
    )

    type: Literal[RpcInputMessageType.END]


class RpcInputEnded(Exception):
    pass


class RpcStreamClose(Exception):
    def __init__(self, close: RpcConnectionClose, reason: str = "") -> None:
        self.close = close
        self.reason = reason
        super().__init__(reason)


class BinaryInput:
    __slots__ = ("_ended", "_queue")

    _ended: bool
    _queue: asyncio.Queue[object]

    def __init__(self) -> None:
        raise TypeError("BinaryInput instances are created by Canon")

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> bytes:
        try:
            return await self.receive()
        except RpcInputEnded:
            raise StopAsyncIteration from None

    @property
    def ended(self) -> bool:
        return self._ended

    async def receive(self) -> bytes:
        if self._ended:
            raise RpcInputEnded("The client ended its binary input")
        item = await self._queue.get()
        if item is _END:
            self._ended = True
            raise RpcInputEnded("The client ended its binary input")
        return cast(bytes, item)

    @classmethod
    def create(cls, max_queue_size: int) -> Self:
        self = cls.__new__(cls)
        self._queue = asyncio.Queue[object](max_queue_size)
        self._ended = False
        return self

    async def enqueue(self, frame: bytes) -> None:
        await self._queue.put(frame)

    async def end_input(self) -> None:
        await self._queue.put(_END)


class BinaryOutput:
    __slots__ = ("_activity", "_connection", "_lock", "_socket")

    _connection: Connection
    _socket: RpcWebSocket
    _lock: asyncio.Lock
    _activity: NotifyActivity | None

    def __init__(self) -> None:
        raise TypeError("BinaryOutput instances are created by Canon")

    @classmethod
    def create(
        cls,
        socket: RpcWebSocket,
        connection: Connection,
        activity: NotifyActivity | None = None,
    ) -> Self:
        self = cls.__new__(cls)
        self._socket = socket
        self._connection = connection
        self._activity = activity
        self._lock = asyncio.Lock()
        return self

    async def send(self, frame: bytes | bytearray | memoryview) -> None:
        if not isinstance(frame, bytes | bytearray | memoryview):
            raise TypeError("BinaryOutput.send() expects bytes")
        async with self._lock:
            if self._connection.closed or self._connection.close_code is not None:
                raise Disconnect(reason="The binary stream is closed")
            data = bytes(frame)
            await self._socket.send_bytes(data)
            await notify_activity(
                self._activity, "stream_frame_sent", self._connection, len(data)
            )
