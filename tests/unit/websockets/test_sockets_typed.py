import asyncio
import json
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Any, Literal

import pytest
from fastapi_canon import Error, Inject, WebSocketNamespace
from fastapi_canon.websockets import ConnectionClose, MessageType, SocketProtocol
from fastapi_canon.websockets.definition import RpcDefinition
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from pydantic import BaseModel, ConfigDict, Field, field_serializer

from tests.fixtures.contracts import contract_of
from tests.fixtures.rpc import socket_of
from tests.fixtures.websockets import app_for, provided
from tests.unit.websockets.testing import WebSocketTestClient


class Ping(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["ping"] = "ping"
    value: int = Field(ge=0)


class Pong(BaseModel):
    type: Literal["pong"] = "pong"
    value: int


channel = WebSocketNamespace("messages")


@socket_of(channel, "ping")
async def ping(message: Ping) -> Pong:
    assert isinstance(message, Ping)
    return Pong(value=message.value + 1)


def service() -> RpcDefinition:
    result = RpcDefinition()
    result.socket("/ping", ping)
    return result


async def test_typed_messages_are_validated_and_serialized() -> None:
    async with WebSocketTestClient(app_for(service()), "/ping") as client:
        await client.send_message('{"type":"ping","value":3}')
        assert await client.next_message() == '{"type":"pong","value":4}'


class Offset:
    value = 10


async def test_message_calls_are_sequential_with_paths_and_invocation_scopes() -> None:
    entered = []
    released = []
    calls = []
    started = asyncio.Event()
    proceed = asyncio.Event()

    async def invocation_offset() -> AsyncIterator[Offset]:
        invocation = len(entered)
        entered.append(invocation)
        try:
            yield Offset()
        finally:
            released.append(invocation)

    channel = WebSocketNamespace("scoped")

    @socket_of(channel)
    async def handle(payload: Ping, multiplier: int, offset: Inject[Offset]) -> Pong:
        calls.append(payload.value)
        if payload.value == 1:
            started.set()
            await proceed.wait()
        return Pong(value=payload.value * multiplier + offset.value)

    service = RpcDefinition()
    service.socket("/messages/{multiplier}", handle)
    app = app_for(service, providers=[provided(invocation_offset)])
    async with WebSocketTestClient(app, "/messages/3") as client:
        await client.send_message('{"value":1}')
        await asyncio.wait_for(started.wait(), 1)
        await client.send_message('{"value":2}')
        assert entered == [0] and calls == [1] and not released
        proceed.set()
        assert json.loads(await client.next_message())["value"] == 13
        assert json.loads(await client.next_message())["value"] == 16
        await client.send_message('{"value":"bad"}')
        assert (await client.closed())[0] == ConnectionClose.PROTOCOL_ERROR
    assert calls == [1, 2]
    assert entered == released == [0, 1]


async def test_disconnect_cancels_a_message_call_and_releases_its_scope() -> None:
    started = asyncio.Event()
    released = asyncio.Event()

    async def offset() -> AsyncIterator[Offset]:
        try:
            yield Offset()
        finally:
            released.set()

    channel = WebSocketNamespace("cancel")

    @socket_of(channel)
    async def handle(message: Ping, offset: Inject[Offset]) -> Pong:
        started.set()
        await asyncio.Future()
        return Pong(value=0)

    service = RpcDefinition()
    service.socket("/cancel", handle)
    app = app_for(service, providers=[provided(offset)])
    async with WebSocketTestClient(app, "/cancel") as client:
        await client.send_message('{"value":1}')
        await asyncio.wait_for(started.wait(), 1)
        await client.socket.client_disconnect(1001)
        await asyncio.wait_for(released.wait(), 1)
        assert await client.closed() is None


async def test_message_handler_exceptions_close_with_declared_errors() -> None:
    class Denied(Exception):
        pass

    channel = WebSocketNamespace("rejections")

    @socket_of(channel)
    async def handle(message: Ping) -> Pong:
        raise Denied("secret")

    service = RpcDefinition()
    service.socket(
        "/denied",
        handle,
        raises=[Error(error=Denied, status=403, code="denied", title="Denied")],
    )
    async with WebSocketTestClient(app_for(service), "/denied") as client:
        await client.send_message('{"value":1}')
        assert await client.closed() == (ConnectionClose.POLICY_VIOLATION, "denied")


async def test_invalid_queued_input_cancels_an_active_invocation_and_its_scope() -> (
    None
):
    started = asyncio.Event()
    released = asyncio.Event()

    async def offset() -> AsyncIterator[Offset]:
        try:
            yield Offset()
        finally:
            released.set()

    channel = WebSocketNamespace("invalid")

    @socket_of(channel)
    async def handle(message: Ping, offset: Inject[Offset]) -> Pong:
        started.set()
        await asyncio.Future()
        return Pong(value=0)

    service = RpcDefinition()
    service.socket("/invalid", handle)
    app = app_for(service, providers=[provided(offset)])
    async with WebSocketTestClient(app, "/invalid") as client:
        await client.send_message('{"value":1}')
        await asyncio.wait_for(started.wait(), 1)
        await client.send_message('{"value":"secret"}')
        assert await client.closed() == (
            ConnectionClose.PROTOCOL_ERROR,
            "Invalid incoming socket message",
        )
        await asyncio.wait_for(released.wait(), 1)


async def test_none_response_is_json_null() -> None:
    channel = WebSocketNamespace("null")

    @socket_of(channel)
    async def handle(message: Ping) -> None:
        pass

    app = RpcDefinition()
    app.socket("/null", handle)
    async with WebSocketTestClient(app_for(app), "/null") as client:
        await client.send_message('{"value":1}')
        assert await client.next_message() == "null"


@pytest.mark.parametrize(
    "message",
    [
        "not JSON",
        '{"value":"3"}',
        '{"value":-1}',
        '{"value":3,"secret":true}',
        '{"type":"other","value":3}',
        b'{"value":3}',
    ],
)
async def test_invalid_messages_close_without_reaching_the_handler(message) -> None:
    async with WebSocketTestClient(app_for(service()), "/ping") as client:
        await client.send_message(message)
        code, reason = await client.closed()
        assert code == ConnectionClose.PROTOCOL_ERROR
        assert "secret" not in reason


async def test_invalid_outgoing_models_cannot_bypass_validation() -> None:
    broken = WebSocketNamespace("broken")

    @socket_of(broken)
    async def invalid(message: Ping) -> Pong:
        response = Pong(value=1)
        response.value = "secret"  # type: ignore[assignment]  # Invalid field value under test.
        return response

    app = RpcDefinition()
    app.socket("/broken", invalid)
    async with WebSocketTestClient(app_for(app), "/broken") as client:
        await client.send_message('{"value":1}')
        assert await client.closed() == (
            ConnectionClose.INTERNAL_ERROR,
            "Invalid outgoing socket message",
        )
        assert client.socket.accepted


def test_contract_has_directional_schemas() -> None:
    document = contract_of(service(), title="Messages").to_openrpc()
    endpoint = document["x-canon-sockets"][0]
    assert endpoint["messageTypes"] == ["text"]
    assert endpoint["messages"] == {
        "client": {"$ref": "#/components/schemas/MessagesPingClientMessage"},
        "server": {"$ref": "#/components/schemas/MessagesPingServerMessage"},
    }
    assert "Ping" in document["components"]["schemas"]


type Incoming = Annotated[Ping | Pong, Field(discriminator="type")]


async def test_discriminated_unions_are_preserved() -> None:
    union = WebSocketNamespace("union")
    received = []

    @socket_of(union)
    async def handle(message: Incoming) -> Pong:
        received.append(message)
        return Pong(value=5)

    app = RpcDefinition()
    app.socket("/union", handle)
    async with WebSocketTestClient(app_for(app), "/union") as client:
        await client.send_message('{"type":"pong","value":4}')
        assert await client.next_message() == '{"type":"pong","value":5}'
    assert isinstance(received[0], Pong)


class AliasedOutput(BaseModel):
    value: int = Field(serialization_alias="wireValue")

    @field_serializer("value")
    def as_text(self, value: int) -> str:
        return str(value)


async def test_serialization_aliases_and_serializers_define_the_output() -> None:
    channel = WebSocketNamespace("aliases")

    @socket_of(channel)
    async def handle(message: Ping) -> AliasedOutput:
        return AliasedOutput(value=3)

    app = RpcDefinition()
    app.socket("/aliases", handle)
    document = contract_of(app, title="Aliases", base_url="ws://h").to_openrpc()
    assert (
        document["components"]["schemas"]["AliasedOutput"]["properties"]["wireValue"][
            "type"
        ]
        == "string"
    )
    async with WebSocketTestClient(app_for(app), "/aliases") as client:
        await client.send_message('{"value":1}')
        assert await client.next_message() == '{"wireValue":"3"}'


def test_typed_sockets_reject_incompatible_framing_and_encoding() -> None:
    with pytest.raises(ProtocolDefinitionError, match="text"):

        @socket_of(WebSocketNamespace("binary"), messages=(MessageType.BINARY,))
        async def binary(message: Ping) -> Pong: ...

    with pytest.raises(ProtocolDefinitionError, match="JSON"):

        @socket_of(
            WebSocketNamespace("encoding"),
            protocol=SocketProtocol("x", encoding="cbor"),
        )
        async def cbor(message: Ping) -> Pong: ...


def test_message_handler_annotations_and_parameters_are_required() -> None:
    with pytest.raises(ProtocolDefinitionError, match="concrete"):

        @socket_of(WebSocketNamespace("unknown"))
        async def unknown(message: Any) -> Pong: ...

    with pytest.raises(ProtocolDefinitionError, match="return annotations"):

        @socket_of(WebSocketNamespace("missing"))
        async def missing(message: Ping): ...

    with pytest.raises(ProtocolDefinitionError, match="required"):

        @socket_of(WebSocketNamespace("default"))
        async def default(message: int = 0) -> int:
            return message

    with pytest.raises(ProtocolDefinitionError, match="passable by name"):

        @socket_of(WebSocketNamespace("positional"))
        async def positional(message: Ping, /) -> Pong: ...

    with pytest.raises(ProtocolDefinitionError, match="also be a path variable"):
        RpcDefinition().socket("/messages/{message}", ping)


def test_message_handler_signature_preserves_both_directions(tmp_path: Path) -> None:
    source = tmp_path / "typing_example.py"
    source.write_text(
        """
from typing import Literal, assert_type
from pydantic import BaseModel
from fastapi_canon import Router

class Ping(BaseModel):
    type: Literal["ping"] = "ping"

class Pong(BaseModel):
    type: Literal["pong"] = "pong"

router = Router(namespace="messages")

@router.socket("/messages")
async def handler(message: Ping) -> Pong:
    assert_type(message, Ping)
    return Ping()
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
    diagnostics = json.loads(result.stdout)["generalDiagnostics"]
    errors = [item for item in diagnostics if item["severity"] == "error"]
    assert len(errors) == 1, diagnostics
    assert errors[0]["rule"] == "reportReturnType"
    assert "Ping" in errors[0]["message"] and "Pong" in errors[0]["message"]
