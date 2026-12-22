import asyncio
import json
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal

import pytest
from fastapi_canon import Inject, WebSocketNamespace
from fastapi_canon.websockets import (
    ConnectionClose,
    MessageType,
    Socket,
    SocketProtocol,
)
from fastapi_canon.websockets.definition import RpcDefinition
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from pydantic import BaseModel

from tests.fixtures.contracts import contract_of
from tests.fixtures.rpc import socket_of
from tests.fixtures.websockets import app_for, provided
from tests.unit.websockets.test_sockets_typed import Ping, Pong
from tests.unit.websockets.testing import WebSocketTestClient


class Ready(BaseModel):
    type: Literal["ready"] = "ready"


type Output = Pong | Ready
type SessionSocket = Socket[Ping, Output]

channel = WebSocketNamespace("sessions")


@socket_of(channel)
async def session(socket: Inject[SessionSocket]) -> None:
    await socket.send(Ready())
    async for message in socket:
        await socket.send(Pong(value=message.value))
        await socket.send(Pong(value=message.value + 1))


def service() -> RpcDefinition:
    app = RpcDefinition()
    app.socket("/session", session)
    return app


async def test_typed_connection_sends_unsolicited_events_and_multiple_replies() -> None:
    async with WebSocketTestClient(app_for(service()), "/session") as client:
        assert await client.next_message() == '{"type":"ready"}'
        for value in (4, 7):
            await client.send_message(json.dumps({"value": value}))
            assert json.loads(await client.next_message())["value"] == value
            assert json.loads(await client.next_message())["value"] == value + 1


@pytest.mark.parametrize(
    "message", ["not JSON", '{"value":"secret"}', '{"value":1,"secret":true}', b"{}"]
)
async def test_typed_connection_rejects_invalid_incoming_messages(message) -> None:
    async with WebSocketTestClient(app_for(service()), "/session") as client:
        assert await client.next_message() == '{"type":"ready"}'
        await client.send_message(message)
        code, reason = await client.closed()
        assert code == ConnectionClose.PROTOCOL_ERROR
        assert "secret" not in reason


async def test_typed_connection_revalidates_mutated_output_and_releases_handler() -> (
    None
):
    released = asyncio.Event()
    local = WebSocketNamespace("invalid")

    @socket_of(local)
    async def invalid(socket: Inject[Socket[Ping, Pong]]) -> None:
        try:
            output = Pong(value=1)
            output.value = "secret"  # type: ignore[assignment]  # Invalid field value under test.
            await socket.send(output)
        finally:
            released.set()

    app = RpcDefinition()
    app.socket("/invalid", invalid)
    async with WebSocketTestClient(app_for(app), "/invalid") as client:
        assert await client.closed() == (
            ConnectionClose.INTERNAL_ERROR,
            "Invalid outgoing socket message",
        )
        await asyncio.wait_for(released.wait(), 1)


async def test_typed_connection_keeps_one_scope_and_releases_it_on_disconnect() -> None:
    entered = []
    released = asyncio.Event()
    cancelled = asyncio.Event()

    class Offset:
        value = 10

    async def connection_offset() -> AsyncIterator[Offset]:
        entered.append(True)
        try:
            yield Offset()
        finally:
            released.set()

    local = WebSocketNamespace("scoped")

    @socket_of(local)
    async def scoped(
        socket: Inject[Socket[Ping, Pong]], multiplier: int, offset: Inject[Offset]
    ) -> None:
        try:
            async for message in socket:
                await socket.send(Pong(value=message.value * multiplier + offset.value))
        finally:
            cancelled.set()

    service = RpcDefinition()
    service.socket("/scoped/{multiplier}", scoped)
    app = app_for(service, providers=[provided(connection_offset)])
    async with WebSocketTestClient(app, "/scoped/3") as client:
        for value in (1, 2):
            await client.send_message(json.dumps({"value": value}))
            assert json.loads(await client.next_message())["value"] == value * 3 + 10
        assert entered == [True] and not released.is_set()
        await client.socket.client_disconnect(1001)
        await asyncio.wait_for(cancelled.wait(), 1)
        await asyncio.wait_for(released.wait(), 1)
        assert await client.closed() is None


def test_typed_connection_exports_directional_schemas() -> None:
    document = contract_of(service(), title="Session").to_openrpc()
    endpoint = document["x-canon-sockets"][0]
    assert endpoint["messageTypes"] == ["text"]
    assert "codec" not in endpoint
    assert endpoint["messages"] == {
        "client": {"$ref": "#/components/schemas/SessionsSessionClientMessage"},
        "server": {"$ref": "#/components/schemas/SessionsSessionServerMessage"},
    }
    schemas = document["components"]["schemas"]
    assert schemas["SessionsSessionClientMessage"] == {
        "$ref": "#/components/schemas/Ping"
    }
    assert schemas["Output"]["anyOf"] == [
        {"$ref": "#/components/schemas/Pong"},
        {"$ref": "#/components/schemas/Ready"},
    ]


def test_typed_connections_require_concrete_types_and_json_text() -> None:
    with pytest.raises(ProtocolDefinitionError, match="concrete"):

        @socket_of(WebSocketNamespace("unknown"))
        async def unknown(socket: Inject[Socket[Any, Pong]]) -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="concrete"):

        @socket_of(WebSocketNamespace("unknown"))
        async def unknown_output(socket: Inject[Socket[Ping, Any]]) -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="text"):

        @socket_of(WebSocketNamespace("binary"), messages=(MessageType.BINARY,))
        async def binary(socket: Inject[SessionSocket]) -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="encoding"):

        @socket_of(
            WebSocketNamespace("encoding"),
            protocol=SocketProtocol("x", encoding="cbor"),
        )
        async def cbor(socket: Inject[SessionSocket]) -> None: ...


def test_connection_annotations_preserve_ide_types_and_reject_wrong_sends(
    tmp_path: Path,
) -> None:
    source = tmp_path / "consumer.py"
    source.write_text(
        """
from typing import assert_type
from pydantic import BaseModel
from fastapi_canon import Router, Inject
from fastapi_canon.websockets import Socket

class Ping(BaseModel):
    value: int
class Pong(BaseModel):
    text: str

type Session = Socket[Ping, Pong]

@Router(namespace="sessions").socket("/session")
async def session(socket: Inject[Session]) -> None:
    assert_type(await socket.receive(), Ping)
    async for message in socket:
        assert_type(message, Ping)
    await socket.send(Pong(text="ok"))
    await socket.send(Ping(value=1))

async def raw(socket: Socket) -> None:
    assert_type(await socket.receive(), str | bytes)
    await socket.send(b"opaque")
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pyright",
            "--pythonpath",
            sys.executable,
            "--pythonversion",
            "3.12",
            "--outputjson",
            str(source),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    errors = [
        item
        for item in json.loads(result.stdout)["generalDiagnostics"]
        if item["severity"] == "error"
    ]
    assert len(errors) == 1, result.stdout
    assert errors[0]["rule"] == "reportArgumentType"
    assert "Ping" in errors[0]["message"] and "Pong" in errors[0]["message"]
