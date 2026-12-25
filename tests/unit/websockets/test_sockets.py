import asyncio
from collections.abc import AsyncIterator
from uuid import UUID

import pytest
from dishka import Scope
from fastapi_canon import Error, Inject, gate
from fastapi_canon.websockets import (
    BinarySocket,
    ConnectionClose,
    Limits,
    Middleware,
    Socket,
    SocketProtocol,
    TextSocket,
)
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.endpoints import SocketEndpoint
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.namespace import WebSocketNamespace
from pydantic import BaseModel

from tests.fixtures.contracts import contract_of
from tests.fixtures.websocket_calls import socket_of
from tests.fixtures.websockets import app_for, provided
from tests.unit.websockets.testing import (
    WebSocketTestClient,
    refused_handshake,
)


class BrowserNotFound(Exception):
    pass


class CdpUnavailable(Exception):
    pass


BROWSER_NOT_FOUND = Error(error=BrowserNotFound, status=404, code="browser_not_found")
CDP_UNAVAILABLE = Error(error=CdpUnavailable, status=502, code="cdp_unavailable")


class Login:
    pass


class Upstream:
    def __init__(self) -> None:
        self.inbox: asyncio.Queue[str | bytes] = asyncio.Queue()
        self.forwarded: list[str | bytes] = []
        self.opened = asyncio.Event()
        self.released = asyncio.Event()

    async def send(self, message: str | bytes) -> None:
        self.forwarded.append(message)
        if message == "fail":
            raise CdpUnavailable("ws://user:secret@chromium/devtools")
        if message == "missing":
            raise BrowserNotFound
        if message == "crash":
            raise RuntimeError("token=secret")
        if message != "quiet":
            await self.inbox.put(message)

    async def messages(self) -> AsyncIterator[str | bytes]:
        while True:
            message = await self.inbox.get()
            if message == "done":
                return
            yield message


async def relay(socket: Socket, upstream: Upstream) -> None:
    async def to_upstream() -> None:
        async for message in socket:
            await upstream.send(message)

    upstream.opened.set()
    try:
        async with asyncio.TaskGroup() as group:
            forwarding = group.create_task(to_upstream())
            async for message in upstream.messages():
                await socket.send(message)
            forwarding.cancel()
    finally:
        upstream.released.set()


browser = WebSocketNamespace("browser")


@socket_of(browser, "cdp", summary="Proxy the Chrome DevTools Protocol.")
async def cdp(socket: Inject[Socket], upstream: Inject[Upstream]) -> None:
    await relay(socket, upstream)


def _service(**options) -> ServiceDefinition:
    service = ServiceDefinition()
    service.socket(
        "/browser/cdp", cdp, raises=(BROWSER_NOT_FOUND, CDP_UNAVAILABLE), **options
    )
    return service


async def test_text_and_binary_messages_pass_through_unchanged() -> None:
    upstream = Upstream()
    payload = bytes(range(256))
    app = app_for(_service(), upstream)
    async with WebSocketTestClient(app, "/browser/cdp") as client:
        await client.send_message('{"id": 1, "method": "Page.enable"}')
        await client.send_message(payload)
        await client.send_message("")
        assert await client.next_message() == '{"id": 1, "method": "Page.enable"}'
        assert await client.next_message() == payload
        assert await client.next_message() == ""
        await client.send_message("done")
        assert await client.closed() == (ConnectionClose.NORMAL, "")

    assert upstream.forwarded[:3] == ['{"id": 1, "method": "Page.enable"}', payload, ""]
    assert upstream.released.is_set()


@pytest.mark.parametrize(
    ("message", "close", "reason"),
    [
        ("missing", ConnectionClose.POLICY_VIOLATION, "browser_not_found"),
        ("fail", ConnectionClose.INTERNAL_ERROR, "cdp_unavailable"),
        ("crash", ConnectionClose.INTERNAL_ERROR, "Internal error"),
    ],
)
async def test_failures_close_with_declared_errors(
    message: str, close: ConnectionClose, reason: str
) -> None:
    upstream = Upstream()
    app = app_for(_service(), upstream)
    async with WebSocketTestClient(app, "/browser/cdp") as client:
        await client.send_message(message)
        assert await client.closed() == (close, reason)

    assert upstream.released.is_set()


async def test_disconnect_cancels_forwarding_and_releases_the_upstream() -> None:
    upstream = Upstream()
    app = app_for(_service(), upstream)
    async with WebSocketTestClient(app, "/browser/cdp") as client:
        await client.send_message("quiet")
        await upstream.opened.wait()
        await client.socket.client_disconnect(1001)
        await asyncio.wait_for(upstream.released.wait(), 1)
        assert await client.closed() is None


async def test_dependency_failures_after_acceptance_use_declared_closes() -> None:
    def connect() -> Upstream:
        raise BrowserNotFound

    app = app_for(_service(), providers=[provided(connect, scope=Scope.SESSION)])
    async with WebSocketTestClient(app, "/browser/cdp") as client:
        assert client.socket.accepted
        assert await client.closed() == (
            ConnectionClose.POLICY_VIOLATION,
            "browser_not_found",
        )


async def test_errors_declared_by_another_socket_stay_internal() -> None:
    @socket_of(WebSocketNamespace("other"), "undeclared")
    async def undeclared(socket: Inject[Socket], upstream: Inject[Upstream]) -> None:
        await relay(socket, upstream)

    service = _service()
    service.socket("/undeclared", undeclared)
    async with WebSocketTestClient(
        app_for(service, Upstream()), "/undeclared"
    ) as client:
        await client.send_message("missing")
        assert await client.closed() == (
            ConnectionClose.INTERNAL_ERROR,
            "Internal error",
        )


async def test_pre_acceptance_failures_reject_the_handshake() -> None:
    @gate
    async def open_session() -> Login:
        raise BrowserNotFound

    app = app_for(_service(), Upstream(), requires=open_session)
    refused = await refused_handshake(app, "/browser/cdp")
    assert refused.status_code == 404
    assert refused.close_code == 1008
    assert refused.reason == refused.problem.code == "browser_not_found"


async def test_handlers_close_with_explicit_codes() -> None:
    channel = WebSocketNamespace("browser")
    cleaned = asyncio.Event()

    @socket_of(channel, "cdp")
    async def proxy(socket: Inject[Socket]) -> None:
        try:
            await socket.close(ConnectionClose.POLICY_VIOLATION, reason="Busy")
            await asyncio.sleep(10)
        finally:
            cleaned.set()

    service = ServiceDefinition()
    service.socket("/cdp", proxy)
    async with WebSocketTestClient(app_for(service), "/cdp") as client:
        assert await client.closed() == (ConnectionClose.POLICY_VIOLATION, "Busy")
        assert cleaned.is_set()


async def test_text_sockets_exchange_only_text() -> None:
    channel = WebSocketNamespace("browser")
    handles: list[object] = []
    rejected: list[TypeError] = []

    @socket_of(channel, "cdp")
    async def proxy(socket: Inject[TextSocket]) -> None:
        handles.append(socket)
        try:
            await socket.send(b"binary")  # type: ignore[arg-type]  # Rejected at runtime.
        except TypeError as error:
            rejected.append(error)
        async for message in socket:
            await socket.send(message + "!")

    service = ServiceDefinition()
    service.socket("/cdp", proxy)
    assert contract_of(service).sockets[0]["messageTypes"] == ["text"]
    async with WebSocketTestClient(app_for(service), "/cdp") as client:
        await client.send_message("page")
        assert await client.next_message() == "page!"
        await client.send_message(b"binary")
        assert await client.closed() == (
            ConnectionClose.PROTOCOL_ERROR,
            "Unsupported binary message",
        )
    assert isinstance(handles[0], TextSocket)
    assert len(rejected) == 1


async def test_binary_sockets_exchange_only_bytes() -> None:
    channel = WebSocketNamespace("display")
    handles: list[object] = []
    rejected: list[TypeError] = []

    @socket_of(channel, "rfb")
    async def relay(socket: Inject[BinarySocket]) -> None:
        handles.append(socket)
        try:
            await socket.send("text")  # type: ignore[arg-type]  # Rejected at runtime.
        except TypeError as error:
            rejected.append(error)
        async for frame in socket:
            await socket.send(frame + b"!")

    service = ServiceDefinition()
    service.socket("/rfb", relay)
    assert contract_of(service).sockets[0]["messageTypes"] == ["binary"]
    async with WebSocketTestClient(app_for(service), "/rfb") as client:
        await client.send_message(b"frame")
        assert await client.next_message() == b"frame!"
        await client.send_message("text")
        assert await client.closed() == (
            ConnectionClose.PROTOCOL_ERROR,
            "Unsupported text message",
        )
    assert isinstance(handles[0], BinarySocket)
    assert len(rejected) == 1


async def test_messages_above_the_limit_close_the_socket() -> None:
    app = app_for(_service(limits=Limits(max_message_bytes=4)), Upstream())
    async with WebSocketTestClient(app, "/browser/cdp") as client:
        await client.send_message("too long")
        assert await client.closed() == (ConnectionClose.MESSAGE_TOO_BIG, "")


async def test_middleware_counts_messages_in_both_directions() -> None:
    class Counter(Middleware):
        def __init__(self) -> None:
            self.sent: list[int] = []
            self.received: list[int] = []

        async def stream_frame_sent(self, connection, size: int) -> None:
            self.sent.append(size)

        async def stream_frame_received(self, connection, size: int) -> None:
            self.received.append(size)

    counter = Counter()
    app = app_for(_service(middleware=[counter]), Upstream())
    async with WebSocketTestClient(app, "/browser/cdp") as client:
        await client.send_message("äb")
        assert await client.next_message() == "äb"
        await client.send_message("done")
        await client.closed()

    assert counter.received == [3, 4]
    assert counter.sent == [3]


async def test_path_variables_are_validated_before_acceptance() -> None:
    channel = WebSocketNamespace("browser")
    seen: list[UUID] = []

    @socket_of(channel, "page")
    async def page(browser_id: UUID, socket: Inject[Socket]) -> None:
        seen.append(browser_id)

    service = ServiceDefinition()
    service.socket("/browsers/{browser_id}/cdp", page)
    browser_id = UUID(int=1)
    app = app_for(service)
    async with WebSocketTestClient(app, f"/browsers/{browser_id}/cdp") as client:
        assert await client.closed() == (ConnectionClose.NORMAL, "")
    refused = await refused_handshake(app, "/browsers/nope/cdp")
    assert refused.status_code == 404
    assert refused.problem.detail == "Invalid path variable"
    assert seen == [browser_id]


def test_contract_exports_sockets_outside_json_rpc_methods() -> None:
    document = contract_of(
        _service(subprotocol="cdp"), title="Browser", base_url="wss://{host}"
    ).to_openrpc()

    assert document["methods"] == []
    assert document["x-canon-sockets"] == [
        {
            "name": "browser.cdp",
            "url": "wss://{host}/browser/cdp",
            "messageTypes": ["text", "binary"],
            "summary": "Proxy the Chrome DevTools Protocol.",
            "variables": {"host": {"default": "{host}"}},
            "subprotocols": ["cdp"],
            "closes": [
                {"code": 1008, "reason": "browser_not_found"},
                {"code": 1011, "reason": "cdp_unavailable"},
            ],
        }
    ]


def test_sockets_must_inject_the_socket_once() -> None:
    channel = WebSocketNamespace("browser")

    with pytest.raises(ProtocolDefinitionError, match="exactly once"):

        @socket_of(channel)
        async def missing() -> None: ...


def test_sockets_must_be_coroutines_returning_none() -> None:
    channel = WebSocketNamespace("browser")

    with pytest.raises(ProtocolDefinitionError, match="async function"):

        @socket_of(channel)
        def blocking(socket: Inject[Socket]) -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="return None"):

        @socket_of(channel)
        async def returning(socket: Inject[Socket]) -> bytes:
            return b""


def test_socket_path_parameters_must_be_path_variables() -> None:
    channel = WebSocketNamespace("browser")

    @socket_of(channel)
    async def page(browser_id: str, socket: Inject[Socket]) -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="browser_id"):
        ServiceDefinition().socket("/cdp", page)


def test_sockets_can_only_be_mounted_once() -> None:
    service = _service()

    with pytest.raises(ProtocolDefinitionError, match="mounted once"):
        service.socket("/other", cdp)


def test_socket_names_share_the_operation_namespace() -> None:
    channel = WebSocketNamespace("browser")

    @channel.method("cdp")
    async def method() -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="Duplicate WebSocket operation"):

        @socket_of(channel, "cdp")
        async def socket(socket: Inject[Socket]) -> None: ...


def test_service_sockets_take_channels_or_a_socket_handler() -> None:
    channel = WebSocketNamespace("terminal")

    @socket_of(channel)
    async def shell(socket: Inject[Socket]) -> None: ...

    async def undecorated(socket: Inject[Socket]) -> None: ...

    service = ServiceDefinition()
    with pytest.raises(ProtocolDefinitionError, match=r"namespaces=... or a"):
        service.socket("/ws")
    with pytest.raises(ProtocolDefinitionError, match="either namespaces"):
        service.socket("/shell", shell, namespaces=(WebSocketNamespace("other"),))
    with pytest.raises(ProtocolDefinitionError, match="only applies to JSON-RPC"):
        service.socket("/shell", shell, path_model=BaseModel)
    with pytest.raises(ProtocolDefinitionError, match=r"@router\.socket\(\)"):
        service.socket("/shell", undecorated)

    endpoint = service.socket("/shell", shell)

    assert isinstance(endpoint, SocketEndpoint)
    assert endpoint.socket.name == "terminal.shell"


CDP = SocketProtocol(
    name="cdp",
    version="1.3",
    schemas=("browser_protocol.json", "js_protocol.json"),
)


async def test_a_declared_protocol_is_exported_and_visible_to_the_handler() -> None:
    channel = WebSocketNamespace("browser")
    seen: list[SocketProtocol | None] = []

    @socket_of(channel, "cdp", protocol=CDP)
    async def cdp(socket: Inject[Socket]) -> None:
        seen.append(socket.protocol)
        for _ in range(2):
            await socket.send(await socket.receive())

    service = ServiceDefinition()
    service.socket("/browser/cdp", cdp)
    document = contract_of(service, title="Browser", base_url="wss://h").to_openrpc()

    assert document["x-canon-sockets"][0]["x-canon-protocol"] == {
        "name": "cdp",
        "version": "1.3",
        "encoding": "json",
        "schemas": ["browser_protocol.json", "js_protocol.json"],
    }
    async with WebSocketTestClient(app_for(service), "/browser/cdp") as client:
        await client.send_message("not JSON")
        await client.send_message(bytes(range(256)))
        assert await client.next_message() == "not JSON"
        assert await client.next_message() == bytes(range(256))
        assert await client.closed() == (ConnectionClose.NORMAL, "")
    assert seen == [CDP]


def test_sockets_without_a_protocol_export_no_protocol() -> None:
    document = contract_of(_service(), title="Browser", base_url="wss://h").to_openrpc()

    assert "x-canon-protocol" not in document["x-canon-sockets"][0]


def test_protocol_declarations_are_validated() -> None:
    assert SocketProtocol("graphql-ws", encoding="json").version is None
    assert SocketProtocol("x", schemas=["a.json"]).schemas == ("a.json",)
    with pytest.raises(ValueError, match="lowercase tokens"):
        SocketProtocol("CDP")
    with pytest.raises(ValueError, match="versions"):
        SocketProtocol("cdp", version=" 1.3")
    with pytest.raises(ValueError, match="encodings"):
        SocketProtocol("cdp", encoding="JSON")
    with pytest.raises(ProtocolDefinitionError, match="sequence of strings"):
        SocketProtocol("cdp", schemas="schema.json")  # type: ignore[arg-type]  # Invalid schemas under test.
    with pytest.raises(ValueError, match="without whitespace"):
        SocketProtocol("cdp", schemas=("a b.json",))
    with pytest.raises(ValueError, match="distinct"):
        SocketProtocol("cdp", schemas=("a.json", "a.json"))

    async def proxy(socket: Inject[Socket]) -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="SocketProtocol"):
        socket_of(WebSocketNamespace("browser"), protocol="cdp")(proxy)
