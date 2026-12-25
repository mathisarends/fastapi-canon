from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Iterable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any, Self, cast
from urllib.parse import urlsplit

from starlette.routing import compile_path
from starlette.types import ASGIApp

from fastapi_canon.error import Problem
from fastapi_canon.errors import CanonError
from fastapi_canon.traversal import iter_contract_routes
from fastapi_canon.websockets.connection import (
    ConnectionClose,
    Disconnect,
)
from fastapi_canon.websockets.endpoints import (
    ENDPOINT_ATTRIBUTE,
    AnyEndpoint,
    SocketEndpoint,
    StreamEndpoint,
)
from fastapi_canon.websockets.streams import (
    InputEndMessage,
    InputMessageType,
)

from .sockets import InMemorySocket
from .transport import complete_handshake, serve

_CLOSED = object()


class CallFailed(CanonError):
    def __init__(
        self,
        numeric_code: int,
        code: str,
        message: str,
        *,
        details: Any = None,
        problem: Problem | None = None,
    ) -> None:
        self.numeric_code = numeric_code
        self.code = code
        self.message = message
        self.details = details
        self.problem = problem
        super().__init__(message)


class SocketClosed(CanonError):
    pass


class StreamCompleted(CanonError):
    pass


class MessageStream:
    def __init__(self, name: str) -> None:
        self._name = name
        self._messages: asyncio.Queue[Any] = asyncio.Queue()

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> Any:
        try:
            return await self.next()
        except StreamCompleted:
            raise StopAsyncIteration from None

    async def next(self, *, timeout_seconds: float | None = None) -> Any:
        async with asyncio.timeout(timeout_seconds):
            message = await self._messages.get()
        if isinstance(message, SocketClosed):
            self._messages.put_nowait(message)
            raise message
        if "payload" in message:
            return message["payload"]
        self._messages.put_nowait(message)
        if "error" in message:
            raise _call_failed(message["error"])
        raise StreamCompleted(f"Message stream {self._name!r} completed")

    def _deliver(self, message: Mapping[str, Any] | SocketClosed) -> None:
        self._messages.put_nowait(message)


@dataclass(frozen=True, slots=True)
class _Capabilities:
    socket: bool
    stream: bool
    input: bool


class WebSocketTestClient:
    def __init__(
        self,
        app: ASGIApp,
        path: str,
        *,
        headers: Mapping[str, str] = {},
        subprotocols: Iterable[str] = (),
    ) -> None:
        self.app = app
        self.socket = InMemorySocket(path, headers=headers, subprotocols=subprotocols)
        self._task: asyncio.Task[None] | None = None
        self._reader: asyncio.Task[None] | None = None
        self._id = 0
        self._notifications: asyncio.Queue[object] = asyncio.Queue()
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._opening: dict[int, MessageStream] = {}
        self._streams: dict[str, MessageStream] = {}
        capabilities = _capabilities(_endpoint_at(app, urlsplit(path).path))
        self._socket = capabilities.socket
        self._stream = capabilities.stream
        self._input = capabilities.input

    async def __aenter__(self) -> Self:
        self._task = asyncio.create_task(serve(self.app, self.socket))
        await complete_handshake(self.socket, self._task)
        if not self._stream:
            self._reader = asyncio.create_task(self._read())
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.socket.client_disconnect()
        try:
            if self._task is not None:
                with suppress(asyncio.CancelledError):
                    await self._task
        finally:
            if self._reader is not None:
                self._reader.cancel()
                await asyncio.gather(self._reader, return_exceptions=True)

    async def request(self, method: str, params: Mapping[str, Any] = {}) -> Any:
        return await self._call(method, params)

    @asynccontextmanager
    async def stream(
        self, name: str, params: Mapping[str, Any] = {}
    ) -> AsyncGenerator[MessageStream]:
        stream = MessageStream(name)
        opened = await self._call(f"{name}.open", params, opening=stream)
        try:
            yield stream
        finally:
            with suppress(SocketClosed, Disconnect):
                await self._call(f"{name}.cancel", opened)
            self._streams.pop(opened["streamId"], None)

    async def notify(self, method: str, params: Mapping[str, Any] = {}) -> None:
        await self.socket.client_send(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": method,
                    "params": dict(params),
                }
            )
        )

    async def next_notification(
        self,
        *,
        timeout_seconds: float | None = None,
    ) -> tuple[str, Any]:
        async with asyncio.timeout(timeout_seconds):
            item = await self._notifications.get()
        if item is _CLOSED:
            self._notifications.put_nowait(_CLOSED)
            raise self._connection_closed()
        return cast(tuple[str, Any], item)

    async def next_message(self) -> str | bytes:
        if not self._socket:
            raise TypeError("next_message() is only available for socket endpoints")
        try:
            return await self.socket.client_receive()
        except Disconnect as error:
            raise SocketClosed(self.socket.closed) from error

    async def send_message(self, message: str | bytes) -> None:
        if not self._socket:
            raise TypeError("send_message() is only available for socket endpoints")
        await self.socket.client_send(message)

    async def next_frame(self) -> bytes:
        if not self._stream or self._socket:
            raise TypeError("next_frame() is only available for binary streams")
        try:
            value = await self.socket.client_receive()
        except Disconnect as error:
            raise SocketClosed(self.socket.closed) from error
        if not isinstance(value, bytes):
            raise TypeError("Expected a binary frame")
        return value

    async def send_frame(self, data: bytes | bytearray | memoryview) -> None:
        if not self._input:
            raise TypeError(
                "send_frame() is only available for binary streams with input"
            )
        await self.socket.client_send(bytes(data))

    async def end_input(self) -> None:
        if not self._input:
            raise TypeError(
                "end_input() is only available for binary streams with input"
            )
        await self.socket.client_send(
            InputEndMessage(type=InputMessageType.END).model_dump_json()
        )

    async def closed(self) -> tuple[ConnectionClose, str] | None:
        if self._task is not None:
            with suppress(asyncio.CancelledError):
                await self._task
        return self.socket.closed

    async def _call(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        opening: MessageStream | None = None,
    ) -> Any:
        if self._stream:
            raise TypeError(
                "request() and stream() are unavailable for binary streams and sockets"
            )
        if self._reader is not None and self._reader.done():
            raise self._connection_closed()
        self._id += 1
        request_id = self._id
        response = asyncio.get_running_loop().create_future()
        self._pending[request_id] = response
        if opening is not None:
            self._opening[request_id] = opening
        try:
            await self.socket.client_send(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": method,
                        "params": dict(params),
                    }
                )
            )
            value = await response
        finally:
            self._pending.pop(request_id, None)
            self._opening.pop(request_id, None)
        if "error" in value:
            raise _call_failed(value["error"])
        return value["result"]

    async def _read(self) -> None:
        try:
            while True:
                message = await self.socket.client_receive()
                value = json.loads(message)
                if not isinstance(value, dict):
                    continue
                if "method" in value:
                    self._notify(value["method"], value["params"])
                else:
                    self._respond(value)
        except Disconnect:
            error = self._connection_closed()
            for response in self._pending.values():
                if not response.done():
                    response.set_exception(error)
            for stream in self._streams.values():
                stream._deliver(error)
            await self._notifications.put(_CLOSED)

    def _notify(self, method: str, params: Any) -> None:
        stream_id = params.get("streamId") if isinstance(params, dict) else None
        stream = None if stream_id is None else self._streams.get(stream_id)
        if stream is not None and stream._name == method:
            stream._deliver(params)
        else:
            self._notifications.put_nowait((method, params))

    def _respond(self, value: dict[str, Any]) -> None:
        request_id = cast(int, value.get("id"))
        opening = self._opening.pop(request_id, None)
        if opening is not None and "result" in value:
            self._streams[value["result"]["streamId"]] = opening
        response = self._pending.get(request_id)
        if response is not None and not response.done():
            response.set_result(value)

    def _connection_closed(self) -> SocketClosed:
        return SocketClosed(self.socket.closed)


def _call_failed(item: Mapping[str, Any]) -> CallFailed:
    data = item.get("data", {})
    problem = Problem.model_validate(data["problem"]) if "problem" in data else None
    return CallFailed(
        item["code"],
        problem.code if problem is not None else data.get("code", ""),
        item["message"],
        details=data.get("details"),
        problem=problem,
    )


def _capabilities(endpoint: AnyEndpoint | None) -> _Capabilities:
    match endpoint:
        case SocketEndpoint():
            return _Capabilities(socket=True, stream=True, input=False)
        case StreamEndpoint():
            return _Capabilities(
                socket=False, stream=True, input=endpoint.stream.has_input
            )
    return _Capabilities(socket=False, stream=False, input=False)


def _endpoint_at(app: ASGIApp, path: str) -> AnyEndpoint | None:
    for effective_path, route in iter_contract_routes(getattr(app, "routes", ())):
        endpoint: AnyEndpoint | None = getattr(
            getattr(route, "endpoint", None), ENDPOINT_ATTRIBUTE, None
        )
        if endpoint is not None and compile_path(effective_path)[0].fullmatch(path):
            return endpoint
    return None
