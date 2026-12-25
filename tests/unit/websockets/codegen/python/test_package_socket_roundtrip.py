import importlib
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
from fastapi_canon import Error, Inject, Router
from fastapi_canon.websockets import (
    BinarySocket,
    ConnectionClose,
    Socket,
    SocketProtocol,
    TextSocket,
)
from fastapi_canon.websockets.codegen import PythonClientOptions
from fastapi_canon.websockets.definition import ServiceDefinition

from tests.fixtures.contracts import contract_of
from tests.fixtures.websocket_calls import socket_of
from tests.fixtures.websocket_runtime import write_python_runtime
from tests.unit.websockets.codegen.client_sockets import LoopbackSocket, UnusedTransport

PACKAGE = "browser_client"


class BrowserNotFound(Exception):
    pass


BROWSER_NOT_FOUND = Error(error=BrowserNotFound, status=404, code="browser_not_found")


browser = Router(namespace="browser")
tabs = Router(namespace="browser.tabs")


@socket_of(browser, "cdp")
async def cdp(socket: Inject[Socket]) -> None:
    async for message in socket:
        if message == "done":
            return
        if message == "missing":
            raise BrowserNotFound
        if message == "crash":
            raise RuntimeError("ws://user:secret@chromium")
        await socket.send(message)


@socket_of(
    tabs,
    "cdp",
    protocol=SocketProtocol("cdp", version="1.3", schemas=("cdp.json",)),
)
async def tab_cdp(tab_id: str, socket: Inject[TextSocket]) -> None:
    await socket.send(tab_id)


@socket_of(Router(namespace="display"), "rfb")
async def rfb(socket: Inject[BinarySocket]) -> None:
    async for frame in socket:
        await socket.send(frame[::-1])


service = ServiceDefinition()
service.socket("/browser/cdp", cdp, raises=(BROWSER_NOT_FOUND,))
service.socket("/browser/tabs/{tab_id}/cdp", tab_cdp, name="tab-cdp")
service.socket("/display/rfb", rfb)


@pytest.fixture(scope="module")
def client_package(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ModuleType]:
    root = tmp_path_factory.mktemp("socket_client")
    document = contract_of(
        service, title="Browser", base_url="ws://localhost"
    ).to_openrpc()
    write_python_runtime(
        document,
        root / PACKAGE,
        PythonClientOptions(package=PACKAGE, client_name="BrowserClient"),
    )
    sys.path.insert(0, str(root))
    importlib.invalidate_caches()
    try:
        yield importlib.import_module(f"{PACKAGE}.websocket")
    finally:
        sys.path.remove(str(root))
        for name in [
            name
            for name in sys.modules
            if name == PACKAGE or name.startswith(f"{PACKAGE}.")
        ]:
            del sys.modules[name]


def _client(package: ModuleType, opened: list | None = None):
    async def opener(endpoint):
        socket = await LoopbackSocket.open(package, endpoint.url, service)
        if opened is not None:
            opened.append((endpoint, socket))
        return socket

    return package.BrowserClient.with_transports(
        UnusedTransport(), socket_opener=opener
    )


async def test_rejected_handshake_preserves_the_close_reason(
    client_package: ModuleType,
) -> None:
    class DeniedError(OSError):
        close_code = 1008
        reason = "browser_not_found"

    async def denied(url: str, **kwargs: object) -> None:
        raise DeniedError

    endpoint = client_package.SocketEndpoint(
        name=client_package.SocketName.BROWSER_CDP, url="ws://localhost/browser/cdp"
    )
    with pytest.raises(client_package.WebSocketConnectError) as failure:
        await client_package.SocketConnectionStream.open(
            endpoint, socket_factory=denied
        )
    assert failure.value.permanent
    assert (failure.value.close_code, failure.value.code) == (1008, "browser_not_found")
    assert isinstance(failure.value.__cause__, DeniedError)


async def test_mixed_messages_round_trip_until_a_normal_close(
    client_package: ModuleType,
) -> None:
    opened: list = []
    client = _client(client_package, opened)

    async with client.browser.cdp() as socket:
        assert isinstance(socket, client_package.Socket)
        await socket.send('{"id":1,"method":"Page.enable"}')
        await socket.send(bytearray(b"\x00\xff"))
        assert await socket.receive() == '{"id":1,"method":"Page.enable"}'
        assert await socket.receive() == b"\x00\xff"
        await socket.send("done")
        assert [message async for message in socket] == []
        with pytest.raises(client_package.WebSocketClosedError):
            await socket.receive()

    endpoint, loopback = opened[0]
    assert endpoint.name is client_package.SocketName.BROWSER_CDP
    assert endpoint.url == "ws://localhost/browser/cdp"
    assert endpoint.message_types == ("text", "binary")
    assert endpoint.protocol is None
    assert loopback.socket.closed == (ConnectionClose.NORMAL, "")


@pytest.mark.parametrize(
    ("message", "failure", "code", "reason"),
    [
        ("missing", "WebSocketRefusedError", 1008, "browser_not_found"),
        ("crash", "WebSocketFailedError", 1011, "internal_error"),
    ],
)
async def test_server_closes_surface_as_transport_errors(
    client_package: ModuleType, message: str, failure: str, code: int, reason: str
) -> None:
    client = _client(client_package)

    with pytest.raises(getattr(client_package, failure)) as raised:
        async with client.browser.cdp() as socket:
            await socket.send(message)
            await socket.receive()

    assert (raised.value.close_code, raised.value.reason) == (code, reason)
    assert raised.value.code == reason


async def test_call_variables_fill_the_socket_url(client_package: ModuleType) -> None:
    opened: list = []
    client = _client(client_package, opened)

    async with client.browser.tabs.cdp(tab_id="tab-7") as socket:
        assert await socket.receive() == "tab-7"
        with pytest.raises(TypeError, match="binary"):
            await socket.send(b"binary")

    endpoint, _ = opened[0]
    assert endpoint.url == "ws://localhost/browser/tabs/tab-7/cdp"
    assert endpoint.message_types == ("text",)
    assert endpoint.protocol == client_package.SocketProtocol(
        name="cdp", version="1.3", schemas=("cdp.json",)
    )


async def test_binary_sockets_exchange_only_bytes(client_package: ModuleType) -> None:
    opened: list = []
    client = _client(client_package, opened)

    async with client.display.rfb() as socket:
        await socket.send(b"\x00\xff")
        assert await socket.receive() == b"\xff\x00"
        with pytest.raises(TypeError, match="text"):
            await socket.send("text")

    endpoint, _ = opened[0]
    assert endpoint.message_types == ("binary",)


def test_single_type_sockets_are_typed_by_their_message_type(
    client_package: ModuleType, tmp_path: Path
) -> None:
    consumer = tmp_path / "consumer.py"
    consumer.write_text(
        """\
from typing import assert_type
from browser_client.websocket import BrowserClient

async def use(client: BrowserClient) -> None:
    async with client.browser.cdp() as mixed:
        assert_type(await mixed.receive(), str | bytes)
    async with client.browser.tabs.cdp(tab_id="tab-7") as text:
        async for message in text:
            assert_type(message, str)
        await text.send("text")
        await text.send(b"frame")
    async with client.display.rfb() as binary:
        async for frame in binary:
            assert_type(frame, bytes)
        await binary.send(b"frame")
        await binary.send("text")
""",
        encoding="utf-8",
    )
    assert client_package.__file__ is not None
    checked = subprocess.run(
        [
            sys.executable,
            "-m",
            "pyright",
            "--pythonpath",
            sys.executable,
            "--pythonversion",
            "3.12",
            "--outputjson",
            str(consumer),
        ],
        cwd=Path(client_package.__file__).parents[2],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    errors = [
        item
        for item in json.loads(checked.stdout)["generalDiagnostics"]
        if item["severity"] == "error"
    ]
    assert [item["rule"] for item in errors] == ["reportArgumentType"] * 2, (
        checked.stdout
    )
    assert 'b"frame"' in errors[0]["message"]
    assert "Literal['text']" in errors[1]["message"]


async def test_clients_without_an_opener_report_unavailable_sockets(
    client_package: ModuleType,
) -> None:
    client = client_package.BrowserClient.with_transports(UnusedTransport())

    with pytest.raises(client_package.WebSocketOpenerError, match="socket opener"):
        async with client.browser.cdp():
            pass
