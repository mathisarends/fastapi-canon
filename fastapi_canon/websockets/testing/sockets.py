from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any, cast

from fastapi_canon.error import Problem
from fastapi_canon.errors import CanonError, ConfigurationError
from fastapi_canon.websockets.closing import CLOSE_CODES
from fastapi_canon.websockets.connection import (
    ConnectionClose,
    Disconnect,
    Handshake,
)


class SocketFaults:
    def __init__(
        self,
        *,
        drop_after: int | None = None,
        drop_when: Callable[[str | bytes], bool] | None = None,
        close_code: ConnectionClose | int = 1006,
        reason: str = "",
        delay: float | Callable[[str | bytes], float] = 0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        half_open: bool = False,
    ) -> None:
        _check_faults(drop_after, delay)
        self.drop_after = drop_after
        self.drop_when = drop_when
        self.close_code = close_code
        self.reason = reason
        self.delay = delay
        self.sleep = sleep
        self.half_open = half_open
        self.frames_sent = 0
        self.blocked = asyncio.Event()
        self.held = asyncio.Event()
        self._send_gate = asyncio.Event()
        self._send_gate.set()
        self._closed = asyncio.Event()
        self._holding = False
        self._held: deque[tuple[asyncio.Queue[Any], str | bytes]] = deque()
        self._bound = False

    @property
    def held_count(self) -> int:
        return len(self._held)

    def hold(self) -> None:
        self._holding = True
        self.held.clear()

    def release(self) -> None:
        self._holding = False
        self.held.clear()
        while self._held:
            queue, frame = self._held.popleft()
            if not self._closed.is_set():
                queue.put_nowait(frame)

    def block(self) -> None:
        self.blocked.clear()
        self._send_gate.clear()

    def unblock(self) -> None:
        self._send_gate.set()

    def bind(self) -> None:
        if self._bound:
            raise ConfigurationError(
                "Use separate SocketFaults instances per socket direction"
            )
        self._bound = True

    def close(self) -> None:
        self._held.clear()
        self._closed.set()
        self._send_gate.set()

    async def deliver(
        self, socket: InMemorySocket, queue: asyncio.Queue[Any], frame: str | bytes
    ) -> None:
        socket.ensure_open()
        if not self._send_gate.is_set():
            self.blocked.set()
            await self._wait(self._send_gate.wait(), socket)
        if self.drop_after == 0 or (
            self.drop_when is not None and self.drop_when(frame)
        ):
            socket.disconnect(Disconnect(self.close_code, self.reason))
            socket.ensure_open()
        duration = self.delay(frame) if callable(self.delay) else self.delay
        if duration < 0:
            raise ConfigurationError("Frame delay must be non-negative")
        if duration:
            await self._wait(self.sleep(duration), socket)
        self.frames_sent += 1
        if not self.half_open:
            if self._holding:
                self._held.append((queue, frame))
                self.held.set()
            else:
                queue.put_nowait(frame)
        if self.drop_after is not None and self.frames_sent >= self.drop_after:
            socket.disconnect(Disconnect(self.close_code, self.reason))

    async def _wait(self, operation: Awaitable[object], socket: InMemorySocket) -> None:
        waiting = asyncio.ensure_future(operation)
        closing = asyncio.create_task(self._closed.wait())
        try:
            await asyncio.wait((waiting, closing), return_when=asyncio.FIRST_COMPLETED)
            socket.ensure_open()
            await waiting
        finally:
            for task in (waiting, closing):
                if not task.done():
                    task.cancel()
            await asyncio.gather(waiting, closing, return_exceptions=True)


def _check_faults(
    drop_after: int | None, delay: float | Callable[[str | bytes], float]
) -> None:
    if drop_after is not None and drop_after < 0:
        raise ConfigurationError("drop_after must be non-negative or None")
    if not callable(delay) and delay < 0:
        raise ConfigurationError("delay must be non-negative")


def _faults(faults: SocketFaults | None) -> SocketFaults:
    return faults if faults is not None else SocketFaults()


class InMemorySocket:
    def __init__(
        self,
        path: str,
        *,
        headers: Mapping[str, str] = {},
        query_params: Mapping[str, str] = {},
        subprotocols: Iterable[str] = (),
        client_to_server: SocketFaults | None = None,
        server_to_client: SocketFaults | None = None,
    ) -> None:
        self._handshake = Handshake(
            path=path,
            headers=dict(headers),
            query_params=dict(query_params),
            subprotocols=tuple(subprotocols),
        )
        self._incoming: asyncio.Queue[Any] = asyncio.Queue()
        self._outgoing: asyncio.Queue[Any] = asyncio.Queue()
        self.accepted = False
        self.subprotocol: str | None = None
        self.denial: HandshakeRejected | None = None
        self.closed: tuple[ConnectionClose, str] | None = None
        self.disconnect_error: Disconnect | None = None
        self.client_to_server = _faults(client_to_server)
        self.server_to_client = _faults(server_to_client)
        self.client_to_server.bind()
        self.server_to_client.bind()
        self._handshake_complete = asyncio.Event()
        self.client = InMemoryClientSocket(self)

    @property
    def handshake(self) -> Handshake:
        return self._handshake

    async def accept(self, subprotocol: str | None = None) -> None:
        self.ensure_open()
        self.accepted = True
        self.subprotocol = subprotocol
        self._handshake_complete.set()

    def deny(self, denial: HandshakeRejected) -> None:
        self.denial = denial
        self.disconnect(Disconnect(denial.close_code or 1006, denial.reason))

    async def receive(self) -> str | bytes:
        return await self._receive(self._incoming)

    async def wait_handshake(self) -> None:
        await self._handshake_complete.wait()

    async def send(self, message: str) -> None:
        await self.server_to_client.deliver(self, self._outgoing, message)

    async def send_bytes(self, data: bytes) -> None:
        await self.server_to_client.deliver(self, self._outgoing, data)

    async def close(self, close: ConnectionClose, reason: str) -> None:
        if self.closed is None:
            self.closed = (close, reason)
        self.disconnect(Disconnect(close, reason))

    async def client_send(self, message: str | bytes) -> None:
        await self.client_to_server.deliver(self, self._incoming, message)

    async def client_receive(self) -> str | bytes:
        return await self._receive(self._outgoing)

    async def client_disconnect(
        self,
        code: ConnectionClose | int = ConnectionClose.NORMAL,
        reason: str = "",
    ) -> None:
        self.disconnect(Disconnect(code, reason))

    def ensure_open(self) -> None:
        if self.disconnect_error is not None:
            error = self.disconnect_error
            raise Disconnect(
                error.code if error.raw_close_code is None else error.raw_close_code,
                error.reason,
            )

    def disconnect(self, error: Disconnect) -> None:
        if self.disconnect_error is not None:
            return
        self.disconnect_error = error
        self.client_to_server.close()
        self.server_to_client.close()
        self._incoming.put_nowait(error)
        self._outgoing.put_nowait(error)
        self._handshake_complete.set()

    async def _receive(self, queue: asyncio.Queue[Any]) -> str | bytes:
        if queue.empty():
            self.ensure_open()
        value = await queue.get()
        if isinstance(value, Disconnect):
            self.ensure_open()
        return cast(str | bytes, value)


class InMemoryClientSocket:
    def __init__(self, socket: InMemorySocket) -> None:
        self.server_socket = socket

    @property
    def close_code(self) -> int | None:
        error = self.server_socket.disconnect_error
        if error is None:
            return None
        return error.raw_close_code or CLOSE_CODES[error.code]

    @property
    def close_reason(self) -> str:
        error = self.server_socket.disconnect_error
        return "" if error is None else error.reason

    async def send(self, message: str | bytes) -> None:
        await self.server_socket.client_send(message)

    async def recv(self) -> str | bytes:
        return await self.server_socket.client_receive()

    async def close(self) -> None:
        await self.server_socket.client_disconnect()


class HandshakeRejected(CanonError):
    def __init__(
        self,
        *,
        status: int | None = None,
        close_code: int | None = None,
        reason: str = "",
        problem: Problem | None = None,
    ) -> None:
        self.status_code = status
        self.close_code = close_code
        self.reason = reason
        self.problem = problem
        super().__init__(reason or "The in-memory handshake was rejected")
