import shutil
import subprocess
import sys
from pathlib import Path
from typing import Annotated

import pytest
from fastapi_canon import Router
from fastapi_canon.websockets import SocketProtocol
from fastapi_canon.websockets.codegen import (
    PythonClientOptions,
    TypeScriptClientOptions,
    UnsupportedSchemaError,
    build_ir,
)
from fastapi_canon.websockets.codegen.options import bind_sockets
from fastapi_canon.websockets.definition import ServiceDefinition
from pydantic import Field

from tests.fixtures.contracts import contract_of
from tests.fixtures.websocket_calls import socket_of
from tests.fixtures.websocket_runtime import (
    write_python_runtime,
    write_typescript_runtime,
)
from tests.unit.websockets.codegen.client_sockets import LoopbackSocket, UnusedTransport
from tests.unit.websockets.codegen.echo_binding import EchoBinding
from tests.unit.websockets.codegen.echo_binding import session as raw_session
from tests.unit.websockets.codegen.helpers import imported_package
from tests.unit.websockets.typed_messages import Ping, Pong
from tests.unit.websockets.typed_messages import session as typed_session

router = Router(namespace="messages")


@socket_of(router, protocol=SocketProtocol("example"))
async def union(
    message: Annotated[Ping | Pong, Field(discriminator="type")],
) -> Annotated[Ping | Pong, Field(discriminator="type")]:
    return message


app = ServiceDefinition()
app.socket("/union", union)


async def test_python_union_messages_round_trip(
    tmp_path: Path,
) -> None:
    document = contract_of(app, title="Union", base_url="ws://h").to_openrpc()
    package_name = "union_client"
    write_python_runtime(
        document,
        tmp_path / package_name,
        PythonClientOptions(package=package_name),
    )
    with imported_package(tmp_path, package_name) as package:

        async def opener(endpoint):
            return await LoopbackSocket.open(package, endpoint.url, app)

        client = package.UnionClient.with_transports(
            UnusedTransport(), socket_opener=opener
        )
        async with client.messages.union() as socket:
            await socket.send(package.Ping(value=3))
            result = await socket.receive()
            assert isinstance(result, package.Ping)
            assert result.value == 3


async def test_raw_protocol_binding_and_typed_connection_share_a_client(
    tmp_path: Path,
) -> None:
    mixed = ServiceDefinition()
    mixed.socket("/typed", typed_session)
    mixed.socket("/echo", raw_session)
    document = contract_of(mixed, title="Mixed", base_url="ws://h").to_openrpc()
    package_name = "mixed_client"
    write_python_runtime(
        document,
        tmp_path / package_name,
        PythonClientOptions(package=package_name, bindings=(EchoBinding(),)),
    )
    with imported_package(tmp_path, package_name) as package:

        async def opener(endpoint):
            return await LoopbackSocket.open(package, endpoint.url, mixed)

        client = package.MixedClient.with_transports(
            UnusedTransport(), socket_opener=opener
        )
        async with client.echo.session() as bound:
            assert await bound.call("not JSON") == "echo:not JSON"
        async with client.sessions.session() as socket:
            assert isinstance(await socket.receive(), package.Ready)
            await socket.send(package.Ping(value=41))
            assert (await socket.receive()).value == 41
            assert (await socket.receive()).value == 42


def test_foreign_bindings_do_not_wrap_already_decoded_messages() -> None:
    class Binding:
        protocol = "example"
        accepts_typed_messages = False

        def bind(self, context):
            raise AssertionError("Typed sockets must not invoke the binding")

    document = contract_of(app, title="Union", base_url="ws://h").to_openrpc()
    with pytest.raises(UnsupportedSchemaError, match="typed JSON"):
        bind_sockets(iter(build_ir(document).sockets), [Binding()], "python")


@pytest.mark.parametrize(
    "messages",
    [
        pytest.param({}, id="missing-directions"),
        pytest.param({"client": {}}, id="missing-server"),
        pytest.param({"client": {}, "server": 1}, id="non-object-server"),
    ],
)
def test_malformed_directional_contracts_are_rejected(messages) -> None:
    document = contract_of(app, title="Union", base_url="ws://h").to_openrpc()
    document["x-canon-sockets"][0]["messages"] = messages
    with pytest.raises(UnsupportedSchemaError, match="client/server"):
        build_ir(document)


def test_union_clients_pass_target_formatting_and_types(
    tmp_path: Path,
) -> None:
    document = contract_of(app, title="Union", base_url="ws://h").to_openrpc()
    python_root = tmp_path / "python_client"
    write_python_runtime(
        document,
        python_root,
        PythonClientOptions(package="python_client"),
    )
    for command in ("check", "format"):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "ruff",
                command,
                "--config",
                str(Path(__file__).parents[4] / "fastapi_canon/websockets/.ruff.toml"),
                *(["--check"] if command == "format" else []),
                str(python_root),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    pnpm = shutil.which("pnpm.cmd") or shutil.which("pnpm")
    if pnpm is None:
        pytest.skip("pnpm is required")
    target = tmp_path / "typescript"
    document["servers"] = [
        {
            "name": "websocket",
            "url": "ws://h/ws",
            "x-canon-transport": {"type": "websocket", "messageEncoding": "json"},
        }
    ]
    write_typescript_runtime(
        document,
        target,
        TypeScriptClientOptions(),
    )
    result = subprocess.run(
        [pnpm, "exec", "prettier", "--check", str(target)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    result = subprocess.run(
        [
            pnpm,
            "exec",
            "tsc",
            "--strict",
            "--target",
            "ES2022",
            "--module",
            "ESNext",
            "--moduleResolution",
            "Bundler",
            "--lib",
            "ES2022,DOM,ESNext.Disposable",
            "--skipLibCheck",
            "--noEmit",
            str(target / "index.ts"),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
