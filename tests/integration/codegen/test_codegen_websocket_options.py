from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, get_type_hints

import httpx2
import pytest
from starlette.types import Receive, Scope, Send
from starlette.websockets import WebSocket
from websockets.asyncio.client import connect

from fastapi_canon.codegen.config import load_config
from fastapi_canon.codegen.generate import generate
from tests.fixtures.app_sdk_sessions import app
from tests.fixtures.server import serve
from tests.unit.websockets.codegen.client_sockets import ControlledSocket
from tests.unit.websockets.codegen.helpers import released_on_exit


def generate_client(root: Path, package: str, target: str) -> ModuleType:
    config = root / "fastapi-canon.toml"
    config.write_text(
        f'''
[codegen]
version = 2
app = "tests.fixtures.{target}"
[codegen.targets.sdk]
language = "python"
output = "sdk"
package = "{package}"
transports = ["websocket"]
''',
        encoding="utf-8",
    )
    generate(load_config(config))
    sys.path.insert(0, str(root / "sdk"))
    try:
        return importlib.import_module(package)
    finally:
        sys.path.pop(0)


@pytest.fixture(scope="module")
def sdk(tmp_path_factory: pytest.TempPathFactory) -> ModuleType:
    return generate_client(
        tmp_path_factory.mktemp("terminal"),
        "terminal_options_sdk",
        "app_sdk_sessions:app",
    )


@pytest.mark.parametrize(
    ("fixture", "package"),
    [
        ("app_sdk_sessions:app", "multi_options"),
        ("app_sdk_sockets:mixed", "direct_options"),
    ],
)
def test_root_websocket_options_cover_public_connection_settings(
    tmp_path: Path, fixture: str, package: str
) -> None:
    client = generate_client(tmp_path, package, fixture)
    method = client.transport.websocket.WebSocketClient.connect
    settings = set(inspect.signature(method).parameters) - {
        "auth",
        "open_connections",
        "path_variables",
        "lazy",
    }
    assert set(client.WebSocketOptions.__optional_keys__) == settings
    assert not client.WebSocketOptions.__required_keys__
    types = get_type_hints(method)
    assert get_type_hints(client.WebSocketOptions) == {k: types[k] for k in settings}


@pytest.mark.parametrize(
    ("settings", "limit"),
    [
        ({}, 1),
        ({"reconnect": True, "reconnect_max_attempts": 3}, 3),
        ({"reconnect": True, "reconnect_max_attempts": 0}, 1),
    ],
)
async def test_shared_socket_is_lazy_and_respects_the_attempt_limit(
    sdk: ModuleType, settings: dict[str, Any], limit: int
) -> None:
    calls: list[str] = []

    async def down(url: str, **kwargs: object) -> None:
        calls.append(url)
        raise sdk.WebSocketConnectError("offline")

    options = sdk.WebSocketOptions(
        **settings, socket_factory=down, reconnect_random=lambda: 0.0
    )
    async with (
        asyncio.timeout(5),
        sdk.ApiClient("https://example.test", websocket=options) as api,
    ):
        assert calls == []
        with pytest.raises(sdk.WebSocketConnectError, match="offline"):
            await api.ping()
        assert calls == ["wss://example.test/ws"] * limit


async def test_next_call_can_open_a_fresh_shared_connection_after_failure(
    sdk: ModuleType,
) -> None:
    calls: list[str] = []

    async def once(url: str, **kwargs: Any) -> Any:
        calls.append(url)
        if len(calls) == 1:
            raise sdk.WebSocketConnectError("offline")
        return await connect(url, **kwargs)

    async with (
        asyncio.timeout(8),
        serve(app) as base,
        sdk.ApiClient(
            "http://unused",
            websocket=sdk.WebSocketOptions(base_url=base, socket_factory=once),
        ) as api,
    ):
        with pytest.raises(sdk.WebSocketConnectError, match="offline"):
            await api.ping()
        assert len(calls) == 1
        assert await api.ping() == "pong"
        assert await api.ping() == "pong"
        assert calls == [f"{base}/ws"] * 2


async def test_session_keeps_its_own_lifetime_and_callbacks(sdk: ModuleType) -> None:
    shared: list[str] = []
    private: list[str] = []
    options = sdk.WebSocketOptions(
        on_state_change=lambda name, state, error: shared.append(state)
    )
    async with (
        asyncio.timeout(10),
        serve(app) as base,
        sdk.ApiClient(base, websocket=options) as api,
    ):
        assert await api.ping() == "pong"
        async with api.terminal.connect(
            reconnect=True,
            on_state_change=lambda name, state, error: private.append(state),
        ) as session:
            assert await session.write(data="hello") == "hello"
            assert session.state is sdk.WebSocketConnectionState.CONNECTED
        assert private == ["connecting", "connected", "closed"]
        assert shared == ["connecting", "connected"]
    assert shared == ["connecting", "connected", "closed"]


async def test_renewal_stops_after_immediate_expiry_without_replaying_messages(
    sdk: ModuleType,
) -> None:
    messages: list[str] = []
    refreshes: list[str] = []
    ended = asyncio.Event()
    connections = 0

    async def expires(scope: Scope, receive: Receive, send: Send) -> None:
        nonlocal connections
        if scope["type"] != "websocket":
            await app(scope, receive, send)
            return
        ws = WebSocket(scope, receive, send)
        await ws.accept()
        connections += 1
        if connections > 2:
            await ws.close(code=1008, reason="stop")
            return
        if connections == 1:
            messages.append(await ws.receive_text())
        await ws.close(code=1008, reason="credentials_expired")

    async def renew(context: Any) -> None:
        refreshes.append(context.url)

    def state_change(name: str, state: str, error: Exception | None) -> None:
        if state == "closed":
            ended.set()

    auth = sdk.ClientAuth(on_credentials_expired=renew)
    options = sdk.WebSocketOptions(
        reconnect=True, reconnect_max_attempts=3, on_state_change=state_change
    )
    async with (
        asyncio.timeout(8),
        serve(expires) as base,
        sdk.ApiClient(base, auth=auth, websocket=options) as api,
    ):
        with pytest.raises(sdk.WebSocketConnectionLostError):
            await api.ping()
        await ended.wait()
        assert len(messages) == 1
        assert connections == 2
        assert refreshes == [f"{base}/ws"]


@pytest.mark.parametrize("rejected", [False, True])
@pytest.mark.parametrize("phase", ["handshake", "reconnect"])
async def test_websocket_renewal_reports_the_cause(
    sdk: ModuleType, phase: str, rejected: bool
) -> None:
    request = httpx2.Request("POST", "https://example.test/refresh")
    denied = httpx2.HTTPStatusError(
        "denied", request=request, response=httpx2.Response(401, request=request)
    )
    cause = denied if rejected else OSError("offline")
    attempts: list[str] = []
    closed: asyncio.Future[Any] = asyncio.get_running_loop().create_future()

    async def open_socket(url: str, **kwargs: Any) -> Any:
        attempts.append(url)
        if phase == "handshake":
            raise sdk.WebSocketConnectError("expired", status=401, permanent=True)
        return await connect(url, **kwargs)

    async def expire(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "websocket":
            await app(scope, receive, send)
            return
        ws = WebSocket(scope, receive, send)
        await ws.accept()
        await ws.receive_text()
        await ws.close(code=1008, reason="credentials_expired")

    async def renew(context: Any) -> None:
        assert context.transport == "websocket"
        raise cause

    def observe(name: str, state: str, error: BaseException | None) -> None:
        if state == "closed":
            closed.set_result(error)

    auth = sdk.ClientAuth(on_credentials_expired=renew)
    options = sdk.WebSocketOptions(
        reconnect=True, socket_factory=open_socket, on_state_change=observe
    )
    async with (
        asyncio.timeout(8),
        serve(expire) as base,
        sdk.ApiClient(base, auth=auth, websocket=options) as api,
    ):
        with pytest.raises(sdk.WebSocketError) as caught:
            await api.ping()
        error = await closed
        assert (caught.value is error) == (phase == "handshake")
        assert isinstance(error, sdk.WebSocketConnectError)
        assert isinstance(error, sdk.TransportError)
        assert error.__cause__ is cause
        assert error.renewal == ("rejected" if rejected else "failed")
        assert error.status == (401 if rejected else None)
        assert error.code == ("http_401" if rejected else "credentials_renewal_failed")
        assert attempts == [f"{base}/ws"]


async def test_socket_urls_follow_the_same_explicit_base_as_live_connections(
    tmp_path: Path,
) -> None:
    client = generate_client(tmp_path, "socket_url_options", "app_sdk_sockets:mixed")
    options = client.WebSocketOptions(base_url="wss://channels.test")
    async with client.ApiClient("https://api.test", websocket=options) as api:
        assert api.sessions.chat_url(room="hi") == "wss://channels.test/sessions/hi"


class Adapter:
    def __init__(self) -> None:
        self.closes = 0

    async def request(self, method, params=None, *, metadata=None):
        if method == "terminal.write":
            return params["data"]
        assert method == "ping"
        return "from adapter"

    async def stream_messages(self):
        for item in ():
            yield item

    async def aclose(self) -> None:
        self.closes += 1


@pytest.mark.parametrize(
    ("options", "closes"), [({}, 0), ({"close_transport": True}, 1)]
)
async def test_custom_transports_are_borrowed_until_the_owner_closes(
    sdk: ModuleType,
    options: dict[str, bool],
    closes: int,
) -> None:
    transport = Adapter()
    adapter = sdk.WebSocketAdapter(transports=transport, **options)
    async with sdk.ApiClient("https://unused.test", websocket=adapter) as api:
        assert await api.ping() == "from adapter"
        async with api.terminal.connect() as session:
            assert await session.write(data="hello") == "hello"
        assert not transport.closes
        assert await api.ping() == "from adapter"
    await api.aclose()
    assert transport.closes == closes


def test_adapter_options_correspond_to_custom_transports(sdk: ModuleType) -> None:
    hints = get_type_hints(sdk.WebSocketAdapter)
    parameters = get_type_hints(sdk.transport.websocket.WebSocketClient.with_transports)
    parameters.pop("return")
    assert hints == parameters
    assert sdk.WebSocketAdapter.__required_keys__ == {"transports"}
    assert sdk.ClientTransport is sdk.transport.websocket.ClientTransport


class SilentSocket(ControlledSocket):
    def __init__(self) -> None:
        super().__init__()
        self.closing = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.close_calls = 0

    async def open(self, url: str, **kwargs: Any) -> SilentSocket:
        return self

    async def send(self, message: str) -> None:
        request = json.loads(message)
        if request.get("method", "").endswith(".open"):
            self.reply(request["id"], result={"streamId": "active"})

    async def close(self) -> None:
        self.close_calls += 1
        self.closing.set()
        await self.release.wait()
        await super().close()


async def test_client_shutdown_needs_no_reply_to_cancel_an_active_subscription(
    sdk: ModuleType,
) -> None:
    socket = SilentSocket()
    options = sdk.WebSocketOptions(
        socket_factory=socket.open, request_timeout_seconds=None
    )
    async with (
        asyncio.timeout(5),
        sdk.ApiClient("https://example.test", websocket=options) as api,
        api.jobs.updates() as stream,
    ):
        await asyncio.wait_for(api.aclose(), 1)
        assert socket.closed
        with pytest.raises(StopAsyncIteration):
            await anext(stream)
    assert socket.close_calls == 1


@pytest.mark.parametrize("close_session", [True, False])
async def test_cancelling_a_close_waiter_preserves_and_rejoins_socket_cleanup(
    sdk: ModuleType, close_session: bool
) -> None:
    socket = SilentSocket()
    socket.release.clear()
    options = sdk.WebSocketOptions(socket_factory=socket.open)
    async with (
        asyncio.timeout(5),
        sdk.ApiClient("https://example.test", websocket=options) as api,
        api.terminal.connect() as session,
    ):
        client = session if close_session else api
        first = asyncio.create_task(client.aclose())
        async with released_on_exit(socket.release):
            await socket.closing.wait()
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            second = asyncio.create_task(client.aclose())
            await asyncio.sleep(0)
            assert not second.done()
        await second
        assert socket.closed
        assert session.closed.done()
    assert socket.close_calls == 1


class SilentAdapter(Adapter):
    def __init__(self) -> None:
        super().__init__()
        self.cancelled: list[str] = []

    async def request(self, method, params=None, *, metadata=None):
        if method.endswith(".open"):
            return {"streamId": "active"}
        if method.endswith(".cancel"):
            self.cancelled.append(params["streamId"])
            await asyncio.Future()
        return await super().request(method, params, metadata=metadata)

    async def stream_messages(self):
        yield await asyncio.Future()


async def test_closing_borrowed_session_sends_cancellation_without_waiting_for_a_reply(
    sdk: ModuleType,
) -> None:
    transport = SilentAdapter()
    async with (
        asyncio.timeout(5),
        sdk.ApiClient(
            "https://example.test", websocket=sdk.WebSocketAdapter(transports=transport)
        ) as api,
        api.terminal.connect() as session,
        session.output(),
    ):
        await asyncio.wait_for(session.aclose(), 1)
        assert transport.cancelled == ["active"]
        assert await api.ping() == "from adapter"
    assert not transport.closes


class BurstSocket(SilentSocket):
    def __init__(self) -> None:
        super().__init__()
        self.burst = [str(n) for n in range(1200)]

    async def send(self, message: str) -> None:
        request = json.loads(message)
        if request.get("method") == "jobs.updates.open":
            self.reply(request["id"], result={"streamId": "active"})
            for value in self.burst:
                self.emit({"payload": {"data": value}})
            self.emit({"complete": True})
        elif request.get("method") == "jobs.updates.cancel":
            self.reply(request["id"], result=None)
        elif request.get("method") == "ping":
            self.reply(request["id"], result="still connected")

    def emit(self, values: dict[str, object]) -> None:
        self.inbox.put_nowait(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "jobs.updates",
                    "params": {"streamId": "active", **values},
                }
            )
        )


@pytest.mark.parametrize("size", [100, 1])
async def test_ready_consumer_drains_a_burst_and_can_keep_using_the_connection(
    sdk: ModuleType, size: int
) -> None:
    socket = BurstSocket()
    overflows: list[str] = []
    options = sdk.WebSocketOptions(
        socket_factory=socket.open,
        stream_queue_size=size,
        on_stream_overflow=lambda method, dropped, queue: overflows.append(queue),
    )
    async with (
        asyncio.timeout(10),
        sdk.ApiClient("https://example.test", websocket=options) as api,
        api.jobs.updates() as stream,
    ):
        assert [item.data async for item in stream] == socket.burst
        assert not overflows
        assert await api.ping() == "still connected"
    assert socket.closed


class StreamAdapter(Adapter):
    def __init__(self) -> None:
        super().__init__()
        self.opened: asyncio.Queue[str] = asyncio.Queue()
        self.acknowledge: dict[str, asyncio.Event] = {}
        self.messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.delivered: asyncio.Queue[str] = asyncio.Queue()
        self.cancellations: list[str] = []
        self.readers = 0

    async def request(self, method, params=None, *, metadata=None):
        if method.endswith(".open"):
            stream_id = str(len(self.acknowledge) + 1)
            gate = asyncio.Event()
            self.acknowledge[stream_id] = gate
            self.opened.put_nowait(stream_id)
            await gate.wait()
            return {"streamId": stream_id}
        if method.endswith(".cancel"):
            self.cancellations.append(params["streamId"])
            return None
        return await super().request(method, params, metadata=metadata)

    async def stream_messages(self):
        self.readers += 1
        try:
            while True:
                message = await self.messages.get()
                yield message
                self.delivered.put_nowait(message["params"]["streamId"])
        finally:
            self.readers -= 1

    async def publish(
        self, stream_id: str, data: str, method: str = "jobs.updates"
    ) -> None:
        self.messages.put_nowait(
            {
                "jsonrpc": "2.0",
                "method": method,
                "params": {"streamId": stream_id, "payload": {"data": data}},
            }
        )
        assert await self.delivered.get() == stream_id


@pytest.mark.parametrize("both_pending", [False, True])
async def test_same_method_streams_route_early_messages_before_enforcing_limits(
    sdk: ModuleType, both_pending: bool
) -> None:
    transport = StreamAdapter()
    reports: list[str] = []
    adapter = sdk.WebSocketAdapter(
        transports=transport,
        stream_queue_size=1,
        on_stream_overflow=lambda method, dropped, queue: reports.append(queue),
    )
    async with (
        asyncio.timeout(5),
        sdk.ApiClient("https://unused.test", websocket=adapter) as api,
    ):
        left, right = api.jobs.updates(), api.jobs.updates()
        a = asyncio.create_task(anext(left))
        first = await transport.opened.get()
        if not both_pending:
            transport.acknowledge[first].set()
            await transport.publish(first, "start")
            await a
            a = asyncio.create_task(anext(left))
        b = asyncio.create_task(anext(right))
        second = await transport.opened.get()
        await transport.publish(first, "left")
        await transport.publish(second, "right")
        transport.acknowledge[second].set()
        transport.acknowledge[first].set()
        assert [(await task).data for task in (a, b)] == ["left", "right"]
        assert not reports
        assert transport.readers == 1
    assert sorted(transport.cancellations) == ["1", "2"]


@pytest.mark.parametrize("prefetch", [False, True])
async def test_opening_a_stream_after_close_reports_connection_loss(
    sdk: ModuleType, prefetch: bool
) -> None:
    async with sdk.ApiClient("https://unused.test") as api:
        deferred = api.jobs.updates()
    stream = deferred if prefetch else api.jobs.updates()
    with pytest.raises(sdk.WebSocketConnectionLostError) as lost:
        await anext(stream)
    assert not lost.value.sent


@pytest.mark.parametrize(
    ("policy", "expected"), [("error", "stream_overflow"), ("drop_oldest", "left")]
)
async def test_pre_ack_overflow_is_scoped_to_the_confirmed_id(
    sdk: ModuleType, policy: str, expected: str
) -> None:
    transport = StreamAdapter()
    reports: list[str] = []
    adapter = sdk.WebSocketAdapter(
        transports=transport,
        stream_queue_size=1,
        stream_overflow=policy,
        on_stream_overflow=lambda method, dropped, queue: reports.append(queue),
    )
    async with (
        asyncio.timeout(5),
        sdk.ApiClient("https://unused.test", websocket=adapter) as api,
    ):
        left, right = api.jobs.updates(), api.jobs.updates()
        a = asyncio.create_task(anext(left))
        first = await transport.opened.get()
        b = asyncio.create_task(anext(right))
        second = await transport.opened.get()
        await transport.publish(first, "discard")
        await transport.publish(second, "right")
        await transport.publish(first, "left")
        transport.acknowledge[first].set()
        transport.acknowledge[second].set()
        left_result, right_result = await asyncio.gather(a, b, return_exceptions=True)
        assert right_result == sdk.Chunk(data="right")
        assert reports == ["subscriber"]
        observed = (
            left_result.code
            if isinstance(left_result, sdk.WebSocketTransportError)
            else left_result.data
        )
        assert observed == expected


@pytest.mark.parametrize("close_earlier_session", [True, False])
async def test_two_sessions_share_one_reader_without_sharing_stream_lifetimes(
    sdk: ModuleType, close_earlier_session: bool
) -> None:
    transport = StreamAdapter()
    adapter = sdk.WebSocketAdapter(transports=transport)
    async with (
        asyncio.timeout(5),
        sdk.ApiClient("https://unused.test", websocket=adapter) as api,
        api.terminal.connect() as first,
        api.terminal.connect() as second,
    ):
        sessions = (first, second)
        streams = (first.output(), second.output())
        pending = []
        ids = []
        for stream in streams:
            pending.append(asyncio.create_task(anext(stream)))
            stream_id = await transport.opened.get()
            ids.append(stream_id)
            transport.acknowledge[stream_id].set()

        assert transport.readers == 1
        await transport.publish(ids[1], "second", "terminal.output")
        await transport.publish(ids[0], "first", "terminal.output")
        assert [(await item).data for item in pending] == ["first", "second"]

        closed, live = (0, 1) if close_earlier_session else (1, 0)
        await sessions[closed].aclose()
        assert transport.cancellations == [ids[closed]]
        assert transport.readers == 1
        await transport.publish(ids[live], "alive", "terminal.output")
        assert (await anext(streams[live])).data == "alive"
        await sessions[live].aclose()
        assert transport.readers == 0
        assert sorted(transport.cancellations) == ["1", "2"]
        assert await api.ping() == "from adapter"
    assert not transport.closes


@pytest.mark.parametrize(
    "options",
    [{"reconnect": True}, {"on_state_change": lambda *args: None}],
    ids=["reconnect", "state-callback"],
)
async def test_dedicated_session_rejects_connection_options_for_shared_transports(
    sdk: ModuleType, options: dict[str, Any]
) -> None:
    transport = Adapter()
    adapter = sdk.WebSocketAdapter(transports=transport)
    async with sdk.ApiClient("https://unused.test", websocket=adapter) as api:
        with pytest.raises(ValueError, match="WebSocketAdapter"):
            async with api.terminal.connect(**options):
                pytest.fail(
                    "The supplied transport cannot implement connection options"
                )
        assert await api.ping() == "from adapter"


async def test_cancelling_a_stream_cannot_displace_the_next_streams_first_message(
    sdk: ModuleType,
) -> None:
    class ClosingAdapter(StreamAdapter):
        async def request(self, method, params=None, *, metadata=None):
            if method.endswith(".cancel") and params["streamId"] == first:
                await self.publish(first, "late")
                await self.publish(second, "first message")
            return await super().request(method, params, metadata=metadata)

    transport = ClosingAdapter()
    async with (
        asyncio.timeout(5),
        sdk.ApiClient(
            "https://unused.test", websocket=sdk.WebSocketAdapter(transports=transport)
        ) as api,
    ):
        left, right = api.jobs.updates(), api.jobs.updates()
        a = asyncio.create_task(left.__aenter__())
        first = await transport.opened.get()
        transport.acknowledge[first].set()
        await a
        b = asyncio.create_task(right.__aenter__())
        second = await transport.opened.get()
        await left.aclose()
        transport.acknowledge[second].set()
        await b
        await transport.publish(second, "next message")
        assert (await anext(right)).data == "first message"
        assert (await anext(right)).data == "next message"
