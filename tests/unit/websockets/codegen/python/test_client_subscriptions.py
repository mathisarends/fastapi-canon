import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import pytest
from fastapi_canon.websockets import (
    Disconnect,
    RpcErrorBinding,
    WebSocketNamespace,
)
from fastapi_canon.websockets.codegen import PythonClientOptions, generate_python_client
from fastapi_canon.websockets.definition import RpcDefinition

from tests.fixtures.websockets import CamelModel
from tests.unit.websockets.codegen.helpers import imported_package
from tests.unit.websockets.testing import InMemorySocket


class SessionParams(CamelModel):
    session_id: str


class SessionEvent(CamelModel):
    value: str


class FailureDetails(CamelModel):
    resource_id: int


class SessionMissing(Exception):
    def __init__(self, resource_id: int) -> None:
        self.resource_id = resource_id


class SocketAdapter:
    def __init__(self, socket: InMemorySocket) -> None:
        self._socket = socket

    async def send(self, message: str) -> None:
        await self._socket.client_send(message)

    async def recv(self) -> str | bytes:
        return await self._socket.client_receive()

    async def close(self) -> None:
        with suppress(Disconnect):
            await self._socket.client_disconnect()


@asynccontextmanager
async def served_socket(
    service: RpcDefinition,
) -> AsyncIterator[Callable[..., Awaitable[SocketAdapter]]]:
    socket = InMemorySocket("/rpc")
    server = asyncio.create_task(service.serve(socket))

    async def socket_factory(*_: object, **__: object) -> SocketAdapter:
        return SocketAdapter(socket)

    try:
        yield socket_factory
    finally:
        await server


@pytest.mark.parametrize(
    ("declared", "error_name", "code", "resource_id"),
    [
        (True, "SessionMissingError", "session_missing", 42),
        (False, "RpcRemoteError", "internal_error", None),
    ],
)
async def test_generated_python_subscription_errors_are_typed(
    tmp_path: Path,
    declared: bool,
    error_name: str,
    code: str,
    resource_id: int | None,
) -> None:
    async with asyncio.timeout(10):
        default = RpcErrorBinding(SessionMissing, code="session_unavailable")
        channel = WebSocketNamespace("session", raises=[default] if declared else [])
        binding = RpcErrorBinding(SessionMissing, details=FailureDetails)

        @channel.stream(raises=[binding] if declared else [])
        async def events() -> AsyncIterator[SessionEvent]:
            yield SessionEvent(value="first")
            raise SessionMissing(42)

        service = RpcDefinition()
        service.socket("/rpc", namespaces=[channel])
        package = f"failure_subscription_client_{declared}"
        generate_python_client(
            service.contract(title="Session", base_url="ws://localhost").to_openrpc(),
            tmp_path / package,
            PythonClientOptions(
                package=package, client_name="SessionClient", with_transport="websocket"
            ),
        )
        with imported_package(tmp_path, package) as module:
            assert not hasattr(module, "SessionUnavailableError")
            async with (
                served_socket(service) as socket_factory,
                module.SessionClient.connect(socket_factory=socket_factory) as client,
            ):
                stream = client.session.events()
                async with aclosing(stream):
                    assert (await asyncio.wait_for(anext(stream), 1)).value == "first"
                    with pytest.raises(getattr(module, error_name)) as caught:
                        await asyncio.wait_for(anext(stream), 1)
                    assert caught.value.code == code
                    details = caught.value.details
                    assert getattr(details, "resource_id", None) == resource_id


async def test_generated_python_subscription_roundtrip(tmp_path: Path) -> None:
    async with asyncio.timeout(10):
        channel = WebSocketNamespace("session")
        stopped = asyncio.Event()

        @channel.stream()
        async def events(params: SessionParams) -> AsyncIterator[SessionEvent]:
            try:
                yield SessionEvent(value=params.session_id)
                await asyncio.Future()
            finally:
                stopped.set()

        service = RpcDefinition()
        service.socket("/rpc", namespaces=(channel,))
        package = "subscription_client"
        generate_python_client(
            service.contract(title="Session", base_url="ws://localhost").to_openrpc(),
            tmp_path / package,
            PythonClientOptions(
                package=package,
                client_name="SessionClient",
                with_transport="websocket",
            ),
        )
        with imported_package(tmp_path, package) as module:
            async with (
                served_socket(service) as socket_factory,
                module.SessionClient.connect(socket_factory=socket_factory) as client,
            ):
                stream = client.session.events(session_id="abc")
                async with aclosing(stream):
                    result = await asyncio.wait_for(anext(stream), 1)
                    assert result.value == "abc"
                await asyncio.wait_for(stopped.wait(), 1)


async def test_subscription_resubscribes_after_reconnect(tmp_path: Path) -> None:
    channel = WebSocketNamespace("session")

    @channel.stream()
    async def events(params: SessionParams) -> AsyncIterator[SessionEvent]:
        yield SessionEvent(value=params.session_id)

    service = RpcDefinition()
    service.socket("/rpc", namespaces=(channel,))
    package = "reconnect_subscription_client"
    generate_python_client(
        service.contract(title="Session", base_url="ws://localhost").to_openrpc(),
        tmp_path / package,
        PythonClientOptions(
            package=package,
            client_name="SessionClient",
            with_transport="websocket",
        ),
    )

    class Socket:
        def __init__(self, generation: int) -> None:
            self.generation = generation
            self.frames: asyncio.Queue[str | BaseException] = asyncio.Queue()
            self.methods: list[str] = []

        async def send(self, raw: str) -> None:
            request = json.loads(raw)
            method = request["method"]
            self.methods.append(method)
            result: Any = None
            if method.endswith(".open"):
                result = {"streamId": "1"}
            self.frames.put_nowait(
                json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
            )
            if method.endswith(".open"):
                self.frames.put_nowait(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "method": "session.events",
                            "params": {
                                "streamId": "1",
                                "payload": {"value": str(self.generation)},
                            },
                        }
                    )
                )

        async def recv(self) -> str:
            frame = await self.frames.get()
            if isinstance(frame, BaseException):
                raise frame
            return frame

        async def close(self) -> None: ...

    sockets: list[Socket] = []

    async def socket_factory(*_: object, **__: object) -> Socket:
        socket = Socket(len(sockets) + 1)
        sockets.append(socket)
        return socket

    with imported_package(tmp_path, package) as module:
        async with module.SessionClient.connect(
            socket_factory=socket_factory,
            reconnect=True,
            reconnect_initial_delay=0.001,
        ) as client:
            stream = client.session.events(session_id="abc")
            async with aclosing(stream):
                assert (await asyncio.wait_for(anext(stream), 1)).value == "1"
                sockets[0].frames.put_nowait(ConnectionResetError("dropped"))
                assert (await asyncio.wait_for(anext(stream), 1)).value == "2"
            assert sockets[1].methods == [
                "session.events.open",
                "session.events.cancel",
            ]
