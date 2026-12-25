import asyncio
import json
from types import ModuleType
from typing import Any, Self

from fastapi_canon.testing import InMemorySocketFactory
from fastapi_canon.websockets import Disconnect
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.testing import InMemoryClientSocket

from tests.fixtures.websockets import app_for


class ControlledSocket:
    def __init__(self) -> None:
        self.inbox: asyncio.Queue[str] = asyncio.Queue()
        self.sent: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.send_gate = asyncio.Event()
        self.send_gate.set()
        self.closed = False

    async def send(self, message: str) -> None:
        self.sent.put_nowait(json.loads(message))
        await self.send_gate.wait()

    async def recv(self) -> str:
        return await self.inbox.get()

    async def close(self) -> None:
        self.closed = True

    def reply(self, request_id: int, **payload: Any) -> None:
        self.inbox.put_nowait(
            json.dumps({"jsonrpc": "2.0", "id": request_id, **payload})
        )


class LoopbackSocket:
    def __init__(
        self,
        package: ModuleType,
        factory: InMemorySocketFactory,
        client: InMemoryClientSocket,
    ) -> None:
        self._package = package
        self._factory = factory
        self._client = client
        self.socket = client.server_socket

    @classmethod
    async def open(
        cls, package: ModuleType, url: str, service: ServiceDefinition
    ) -> Self:
        factory = InMemorySocketFactory(app_for(service))
        return cls(package, factory, await factory(url))

    async def receive(self) -> str | bytes:
        try:
            return await self._client.recv()
        except Disconnect:
            raise self._close_error() from None

    def _close_error(self) -> Exception:
        code, reason = self._client.close_code, self._client.close_reason
        if code == 1000:
            return self._package.WebSocketClosedError("closed")
        failure = (
            self._package.WebSocketRefusedError
            if code == 1008
            else self._package.WebSocketFailedError
        )
        return failure(code, reason)

    async def send(self, message: str | bytes) -> None:
        await self._client.send(message)

    async def aclose(self) -> None:
        await self._factory.close()


class UnusedTransport:
    async def aclose(self) -> None: ...
