from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Mapping
from urllib.parse import unquote, urlsplit

from pydantic import ValidationError
from starlette.types import ASGIApp, Message, Scope

from fastapi_canon.error import Problem
from fastapi_canon.error.delivery import close_code
from fastapi_canon.errors import CanonStateError, ConfigurationError
from fastapi_canon.websockets.closing import CLOSE_CODES
from fastapi_canon.websockets.connection import (
    ConnectionClose,
    Disconnect,
)

from .sockets import HandshakeRejected, InMemoryClientSocket, InMemorySocket


class InMemorySocketFactory:
    def __init__(
        self,
        app: ASGIApp,
        *,
        configure: Callable[[InMemorySocket, int], None] | None = None,
    ) -> None:
        self.app = app
        self.configure = configure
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
        serving = asyncio.create_task(serve(self.app, socket))
        self._tasks.append(serving)
        await complete_handshake(socket, serving)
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


async def serve(app: ASGIApp, socket: InMemorySocket) -> None:
    connection = _ASGIConnection(socket)
    try:
        await app(connection.scope, connection.receive, connection.send)
    finally:
        if socket.disconnect_error is None:
            await socket.close(
                ConnectionClose.INTERNAL_ERROR,
                "ASGI application ended without closing the connection",
            )


async def complete_handshake(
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
