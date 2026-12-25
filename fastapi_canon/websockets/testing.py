from __future__ import annotations

import asyncio
import json
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any, Self, cast
from urllib.parse import unquote, urlsplit

from pydantic import ValidationError
from starlette.routing import compile_path
from starlette.types import ASGIApp, Message, Scope

from fastapi_canon.error import Problem
from fastapi_canon.error.delivery import close_code
from fastapi_canon.errors import CanonError, CanonStateError, ConfigurationError
from fastapi_canon.traversal import iter_contract_routes

from .connection import (
    ConnectionClose,
    Disconnect,
    Handshake,
)
from .endpoints import (
    ENDPOINT_ATTRIBUTE,
    AnyEndpoint,
    SocketEndpoint,
    StreamEndpoint,
)
from .streams import (
    InputEndMessage,
    InputMessageType,
)
from .websocket import CLOSE_CODES

_CLOSED = object()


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
        # smelt: ignore-next[visibility/prefer-private-symbol] -- consumer frame counter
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


class InMemorySocketFactory:
    def __init__(
        self,
        app: ASGIApp,
        *,
        configure: Callable[[InMemorySocket, int], None] | None = None,
    ) -> None:
        self.app = app
        self.configure = configure
        # smelt: ignore-next[visibility/prefer-private-symbol] -- consumer retry counter
        self.attempts = 0
        self.sockets: list[InMemorySocket] = []
        self._tasks: list[asyncio.Task[None]] = []
        self._rejections: deque[HandshakeRejected] = deque()
        self._closed = False

    # smelt: ignore-next[typing/redundant-optional-collection] -- clients pass None
    async def __call__(
        self,
        url: str,
        *,
        subprotocols: list[str] | None = None,
        additional_headers: Mapping[str, str] | None = None,
    ) -> InMemoryClientSocket:
        if self._closed:
            raise CanonStateError("The in-memory socket factory is closed")
        self.attempts += 1
        if self._rejections:
            raise self._rejections.popleft()
        target = urlsplit(url)
        path = unquote(target.path) or "/"
        socket = InMemorySocket(
            f"{path}?{target.query}" if target.query else path,
            headers=additional_headers if additional_headers is not None else {},
            subprotocols=subprotocols if subprotocols is not None else (),
        )
        if self.configure is not None:
            self.configure(socket, self.attempts)
        self.sockets.append(socket)
        serving = asyncio.create_task(_serve(self.app, socket))
        self._tasks.append(serving)
        await _complete_handshake(socket, serving)
        return socket.client

    async def __aenter__(self) -> InMemorySocketFactory:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    def reject_next(
        self,
        *,
        status: int | None = None,
        close_code: int | None = None,
        reason: str = "",
    ) -> None:
        if status is None and close_code is None:
            raise ConfigurationError("Provide a handshake status or close_code")
        self._rejections.append(
            HandshakeRejected(status=status, close_code=close_code, reason=reason)
        )

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for socket in self.sockets:
            await socket.client_disconnect()
        outcomes = await asyncio.gather(*self._tasks, return_exceptions=True)
        for outcome in outcomes:
            if isinstance(outcome, Exception):
                raise outcome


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
        self._task = asyncio.create_task(_serve(self.app, self.socket))
        await _complete_handshake(self.socket, self._task)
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


async def _serve(app: ASGIApp, socket: InMemorySocket) -> None:
    connection = _ASGIConnection(socket)
    try:
        await app(connection.scope, connection.receive, connection.send)
    finally:
        if socket.disconnect_error is None:
            await socket.close(
                ConnectionClose.INTERNAL_ERROR,
                "ASGI application ended without closing the connection",
            )


async def _complete_handshake(
    socket: InMemorySocket, serving: asyncio.Task[None]
) -> None:
    handshake = asyncio.create_task(socket.wait_handshake())
    try:
        await asyncio.wait((serving, handshake), return_when=asyncio.FIRST_COMPLETED)
        if serving.done():
            serving.result()
        if socket.denial is not None:
            raise socket.denial
        if not socket.accepted:
            socket.ensure_open()
    except BaseException:
        await socket.client_disconnect()
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
        raise
    finally:
        handshake.cancel()
        await asyncio.gather(handshake, return_exceptions=True)


class _ASGIConnection:
    def __init__(self, socket: InMemorySocket) -> None:
        self.socket = socket
        self._connecting = True
        self._status: int | None = None
        self._body = bytearray()
        url = urlsplit(socket.handshake.path)
        self.scope: Scope = {
            "type": "websocket",
            "asgi": {"version": "3.0", "spec_version": "2.5"},
            "scheme": "ws",
            "path": unquote(url.path),
            "raw_path": url.path.encode("utf-8"),
            "query_string": url.query.encode("utf-8"),
            "root_path": "",
            "headers": [
                (key.lower().encode("latin-1"), value.encode("latin-1"))
                for key, value in socket.handshake.headers.items()
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
            "subprotocols": list(socket.handshake.subprotocols),
            "state": {},
            "extensions": {"websocket.http.response": {}},
        }

    async def receive(self) -> Message:
        if self._connecting:
            self._connecting = False
            return {"type": "websocket.connect"}
        try:
            frame = await self.socket.receive()
        except Disconnect as error:
            return {
                "type": "websocket.disconnect",
                "code": error.raw_close_code or CLOSE_CODES[error.code],
                "reason": error.reason,
            }
        return {
            "type": "websocket.receive",
            "text" if isinstance(frame, str) else "bytes": frame,
        }

    async def send(self, message: Message) -> None:
        match message["type"]:
            case "websocket.accept":
                await self.socket.accept(message.get("subprotocol"))
            case "websocket.send":
                if message.get("bytes") is not None:
                    await self.socket.send_bytes(message["bytes"])
                else:
                    await self.socket.send(message["text"])
            case "websocket.close":
                code = message.get("code", 1000)
                reason = message.get("reason") or ""
                if self.socket.accepted:
                    error = Disconnect(code, reason)
                    self.socket.closed = (error.code, error.reason)
                    self.socket.disconnect(error)
                else:
                    self.socket.deny(HandshakeRejected(close_code=code, reason=reason))
            case "websocket.http.response.start":
                self._status = message["status"]
            case "websocket.http.response.body":
                self._body.extend(message.get("body", b""))
                if not message.get("more_body", False):
                    self.socket.deny(self._denial())
            case _:
                raise ConfigurationError(
                    f"Unsupported ASGI WebSocket message: {message['type']}"
                )

    def _denial(self) -> HandshakeRejected:
        status = 500 if self._status is None else self._status
        try:
            problem = Problem.model_validate_json(bytes(self._body))
        except ValidationError:
            problem = None
        return HandshakeRejected(
            status=status,
            close_code=close_code(status),
            reason=self._body.decode("utf-8", errors="replace")
            if problem is None
            else problem.code,
            problem=problem,
        )
