import asyncio
import importlib
import json
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing, asynccontextmanager, contextmanager
from copy import deepcopy
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from fastapi_canon import Router
from fastapi_canon.websockets.codegen import PythonClientOptions
from fastapi_canon.websockets.definition import ServiceDefinition
from pydantic import TypeAdapter

from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websocket_runtime import write_python_runtime
from tests.fixtures.websockets import app_for
from tests.unit.websockets.codegen.client_sockets import ControlledSocket
from tests.unit.websockets.codegen.helpers import (
    auth_session,
    imported_package,
    released_on_exit,
)


class StubTransport:
    def __init__(self, result: Any = None) -> None:
        self.result = result
        self.closed = 0

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        metadata=None,
    ) -> Any:
        return self.result

    async def stream_messages(self) -> AsyncIterator[dict[str, Any]]:
        if False:
            yield {}

    async def aclose(self) -> None:
        self.closed += 1


@pytest.fixture
def runtime(generated_client: ModuleType) -> ModuleType:
    return importlib.import_module(f"{generated_client.__name__}.internal")


async def test_client_core_wraps_response_validation_with_the_route(
    runtime: ModuleType,
) -> None:
    core = runtime.WebSocketClientCore(StubTransport("wrong"))
    route = runtime.WebSocketRouteInfo(
        method="math.count",
        result_adapter=TypeAdapter(int),
    )

    with pytest.raises(runtime.WebSocketResponseValidationError) as raised:
        await core.request(route)

    assert raised.value.method == "math.count"


async def test_client_core_closes_an_owned_transport_once(
    runtime: ModuleType,
) -> None:
    transport = StubTransport()
    core = runtime.WebSocketClientCore(transport)

    await core.aclose()
    await core.aclose()

    assert transport.closed == 1


def test_connection_info_resolves_declared_variables(runtime: ModuleType) -> None:
    server = runtime.WebSocketConnectionInfo(
        name="control",
        url="wss://{host}/{sessionId}",
        variables={
            "host": runtime.WebSocketConnectionVariable("api.example.com"),
            "sessionId": runtime.WebSocketConnectionVariable("demo"),
        },
    )

    assert server.resolve({"sessionId": "s-123"}) == "wss://api.example.com/s-123"


def test_connection_info_rejects_unknown_variables(runtime: ModuleType) -> None:
    server = runtime.WebSocketConnectionInfo(name="control", url="wss://example.com")

    with pytest.raises(ValueError, match="Unknown variables"):
        server.resolve({"token": "secret"})


async def test_binary_websocket_stream_sends_and_receives_raw_frames(
    document: dict[str, Any], tmp_path
) -> None:
    deployed = deepcopy(document)
    deployed["servers"] = [
        {
            "name": "control",
            "url": "wss://api/ws",
            "x-canon-transport": {
                "type": "websocket",
                "messageEncoding": "json",
            },
        }
    ]
    deployed["x-canon-binary-streams"] = [
        {
            "name": "voice",
            "url": "wss://media/{sessionId}",
            "direction": "server-to-client",
            "mediaType": "audio/pcm;rate=24000",
            "frameType": "binary",
            "variables": {"sessionId": {"default": "demo"}},
        }
    ]
    package = "voice_client"
    write_python_runtime(
        deployed,
        tmp_path / package,
        PythonClientOptions(package=package),
    )

    class Socket:
        def __init__(self) -> None:
            self.sent: list[bytes] = []
            self.closed = False

        async def send(self, message: bytes) -> None:
            self.sent.append(message)

        async def recv(self) -> bytes:
            return b"assistant-pcm"

        async def close(self) -> None:
            self.closed = True

    socket = Socket()

    async def factory(
        url: str,
        *,
        subprotocols: list[str] | None,
        additional_headers: dict[str, str] | None,
    ):
        assert url == "wss://media/turn-1"
        assert subprotocols is None
        assert additional_headers is None
        return socket

    with imported_package(tmp_path, package):
        media = importlib.import_module(f"{package}.websocket.streams")
        endpoint = media.BinaryStreamEndpoint(
            name=media.BinaryStreamName.VOICE,
            url="wss://media/turn-1",
            media_type="audio/pcm;rate=24000",
        )
        stream = await media.BinaryWebSocketStream.open(
            endpoint, socket_factory=factory
        )

        assert await stream.receive() == b"assistant-pcm"
        await stream.aclose()

        assert socket.sent == []
        assert socket.closed is True


class ClosingTransport:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.closed = 0

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        metadata=None,
    ) -> Any:
        return {"streamId": "1"}

    async def stream_messages(self) -> AsyncIterator[dict[str, Any]]:
        if self.error is not None:
            raise self.error
        if False:
            yield {}

    async def aclose(self) -> None:
        self.closed += 1


@pytest.mark.parametrize("failure", [None, RuntimeError("socket died")])
async def test_reopening_after_a_stream_ended_without_completion_never_hangs(
    runtime: ModuleType, failure: Exception | None
) -> None:
    core = runtime.WebSocketClientCore(ClosingTransport(failure))
    route = runtime.WebSocketStreamInfo("tasks.updated", TypeAdapter(dict))
    async with asyncio.timeout(2):
        for _ in range(2):
            with pytest.raises(runtime.WebSocketTransportError):
                await anext(core.open_message_stream(route))
        await core.aclose()


async def time_out_slow_call(runtime, transport, socket):
    transport._request_timeout_seconds = 0
    abandoned = asyncio.create_task(transport.request("slow"))
    first = await socket.sent.get()
    with pytest.raises(runtime.WebSocketTransportError, match="timed out"):
        await abandoned
    transport._request_timeout_seconds = None
    return first


async def cancel_slow_call(runtime, transport, socket):
    abandoned = asyncio.create_task(transport.request("slow"))
    first = await socket.sent.get()
    abandoned.cancel()
    with pytest.raises(asyncio.CancelledError):
        await abandoned
    return first


@pytest.mark.parametrize(
    "abandon", [time_out_slow_call, cancel_slow_call], ids=["timeout", "cancel"]
)
async def test_late_duplicate_and_unknown_responses_leave_other_calls_alive(
    websocket_runtime: ModuleType, abandon
) -> None:
    async with asyncio.timeout(10):
        socket = ControlledSocket()
        transport = websocket_runtime.WebSocketTransport(
            socket, request_timeout_seconds=None
        )
        async with aclosing(transport):
            first = await abandon(websocket_runtime, transport, socket)
            assert not transport._pending

            control = await socket.sent.get()
            assert control == {
                "jsonrpc": "2.0",
                "method": "$/cancelRequest",
                "params": {"id": first["id"]},
            }

            other = asyncio.create_task(transport.request("fast"))
            second = await socket.sent.get()
            socket.reply(first["id"], result="late")
            socket.reply(123456, error={"code": -32601, "message": "unknown"})
            socket.reply(second["id"], result="ok")
            socket.reply(second["id"], result="duplicate")
            assert await other == "ok"
            last = asyncio.create_task(transport.request("later"))
            third = await socket.sent.get()
            socket.reply(third["id"], result="still connected")
            assert await last == "still connected"
            assert not transport.closed.done()
        assert not transport._pending
        assert transport._reader.done()


class ClientDeadlines:
    def __init__(self, monkeypatch, runtime):
        self.created = asyncio.Queue()
        module = importlib.import_module(runtime.WebSocketTransport.__module__)
        proxy = SimpleNamespace(**vars(asyncio))
        proxy.timeout = self.timeout
        monkeypatch.setattr(module, "asyncio", proxy)

    def timeout(self, delay):
        waiting = asyncio.timeout(None)
        if delay is not None:
            self.created.put_nowait((delay, waiting))
        return waiting

    async def next(self):
        return await asyncio.wait_for(self.created.get(), 1)

    def expire(self, waiting):
        waiting.reschedule(asyncio.get_running_loop().time())


async def test_cancel_before_request_starts_sends_no_frames(websocket_runtime):
    async with asyncio.timeout(10):
        socket = ControlledSocket()
        transport = websocket_runtime.WebSocketTransport(
            socket, request_timeout_seconds=None
        )
        task = asyncio.create_task(transport.request("unsent"))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert socket.sent.empty()
        assert not transport._pending
        assert not transport._cancellations
        await transport.aclose()


async def test_best_effort_cancel_workers_have_bounded_capacity(
    websocket_runtime, monkeypatch
):
    module = importlib.import_module(websocket_runtime.WebSocketTransport.__module__)
    monkeypatch.setattr(module, "_MAX_CANCEL_SENDS", 2)
    socket = ControlledSocket()
    transport = websocket_runtime.WebSocketTransport(
        socket, request_timeout_seconds=None
    )
    tasks = [asyncio.create_task(transport.request("work")) for _ in range(3)]
    for _ in tasks:
        await socket.sent.get()
    socket.send_gate.clear()
    for task in tasks:
        task.cancel()
    outcomes = await asyncio.gather(*tasks, return_exceptions=True)
    assert all(isinstance(e, asyncio.CancelledError) for e in outcomes)
    assert len(transport._cancellations) == 2
    await transport.aclose()
    assert not transport._cancellations
    assert not transport._pending


async def cancel_work(runtime, task, clock, waiting):
    task.cancel("user cancelled")
    with pytest.raises(asyncio.CancelledError, match="user cancelled"):
        await task


async def expire_work(runtime, task, clock, waiting):
    clock.expire(waiting)
    with pytest.raises(runtime.WebSocketRequestTimeoutError):
        await task


@pytest.mark.parametrize(
    "abandon", [cancel_work, expire_work], ids=["cancel", "timeout"]
)
async def test_abandoned_call_cancels_server_once_and_preserves_local_outcome(
    websocket_runtime, monkeypatch, abandon
):
    async with asyncio.timeout(10):
        from fastapi_canon.websockets.testing import InMemorySocketFactory

        before = asyncio.all_tasks()
        clock = ClientDeadlines(monkeypatch, websocket_runtime)
        router = Router(namespace="cancellation")
        entered, stopped = asyncio.Event(), asyncio.Event()
        controls = []

        @router.ws.method()
        async def work() -> None:
            entered.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                stopped.set()
                raise

        @router.ws.method()
        async def ping() -> str:
            return "pong"

        def configure(socket, attempt):
            def record(frame):
                message = json.loads(frame)
                if message.get("method") == "$/cancelRequest":
                    controls.append(message)
                return False

            socket.client_to_server.drop_when = record

        app = ServiceDefinition()
        app.socket("/ws", groups=[group_of(router)])
        async with InMemorySocketFactory(app_for(app), configure=configure) as factory:
            transport = await websocket_runtime.WebSocketTransport.open(
                "ws://test/ws", socket_factory=factory, request_timeout_seconds=5
            )
            async with aclosing(transport):
                task = asyncio.create_task(transport.request("cancellation.work"))
                duration, waiting = await clock.next()
                assert duration == 5
                await asyncio.wait_for(entered.wait(), 1)
                await abandon(websocket_runtime, task, clock, waiting)
                await asyncio.wait_for(stopped.wait(), 1)
                assert controls == [
                    {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": 1}}
                ]
                assert not transport._pending
                transport._request_timeout_seconds = None
                assert await transport.request("cancellation.ping") == "pong"
                assert not transport.closed.done()
            assert not transport._cancellations
        assert not asyncio.all_tasks() - before


@pytest.mark.parametrize("ending", ["close", "disconnect", "expiry"])
async def test_background_cancel_send_is_bounded_and_cleaned_up(
    websocket_runtime, monkeypatch, ending
):
    async with asyncio.timeout(10):
        before = asyncio.all_tasks()
        clock = ClientDeadlines(monkeypatch, websocket_runtime)
        socket = ControlledSocket()
        transport = websocket_runtime.WebSocketTransport(
            socket, request_timeout_seconds=None
        )
        task = asyncio.create_task(transport.request("work"))
        await socket.sent.get()
        socket.send_gate.clear()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        duration, waiting = await clock.next()
        assert duration == 1.0
        control = await socket.sent.get()
        assert control["method"] == "$/cancelRequest"
        sends = tuple(transport._cancellations)
        assert len(sends) == 1 and not sends[0].done()
        if ending == "expiry":
            clock.expire(waiting)
            await asyncio.wait_for(asyncio.gather(*sends), 1)
        elif ending == "disconnect":
            socket.inbox.put_nowait("invalid JSON")
            await transport.closed
        await transport.aclose()
        assert not transport._pending
        assert not transport._cancellations
        assert all(t.done() for t in sends)
        assert not asyncio.all_tasks() - before


async def test_cancel_send_failure_is_consumed_and_does_not_close_transport(
    websocket_runtime,
):
    async with asyncio.timeout(10):

        class Socket(ControlledSocket):
            async def send(self, message):
                if json.loads(message)["method"] == "$/cancelRequest":
                    raise RuntimeError("control cannot be sent")
                await super().send(message)

        socket = Socket()
        transport = websocket_runtime.WebSocketTransport(
            socket, request_timeout_seconds=None
        )
        async with aclosing(transport):
            task = asyncio.create_task(transport.request("work"))
            await socket.sent.get()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            sends = tuple(transport._cancellations)
            await asyncio.gather(*sends)
            await asyncio.sleep(0)
            assert not transport._cancellations
            assert not transport.closed.done()


async def test_close_before_cancellation_skips_control_on_original_and_new_socket(
    websocket_runtime,
):
    async with asyncio.timeout(10):
        socket = ControlledSocket()
        old = websocket_runtime.WebSocketTransport(socket, request_timeout_seconds=None)
        task = asyncio.create_task(old.request("work"))
        await socket.sent.get()
        await old.aclose()
        with pytest.raises(websocket_runtime.WebSocketConnectionLostError):
            await task
        new_socket = ControlledSocket()
        new = websocket_runtime.WebSocketTransport(
            new_socket, request_timeout_seconds=None
        )
        async with aclosing(new):
            old._cancel_request(1)
            await asyncio.sleep(0)
            assert socket.sent.empty()
            assert new_socket.sent.empty()
            assert not old._cancellations


async def test_late_response_from_a_served_endpoint_keeps_the_client_usable(
    websocket_runtime: ModuleType,
) -> None:
    async with asyncio.timeout(10):
        from fastapi_canon.websockets.testing import InMemorySocketFactory

        baseline = asyncio.all_tasks()
        router = Router(namespace="resilience")
        entered, release = asyncio.Event(), asyncio.Event()

        @router.ws.method()
        async def slow() -> str:
            entered.set()
            await release.wait()
            return "late"

        @router.ws.method()
        async def fast() -> str:
            return "ok"

        service = ServiceDefinition()
        service.socket("/ws", groups=[group_of(router)])

        def configure(socket, attempt):
            socket.server_to_client.hold()

        async with InMemorySocketFactory(
            app_for(service), configure=configure
        ) as factory:
            transport = await websocket_runtime.WebSocketTransport.open(
                "ws://test/ws", socket_factory=factory, request_timeout_seconds=None
            )
            async with aclosing(transport), released_on_exit(release):
                pending = asyncio.create_task(transport.request("resilience.slow"))
                await entered.wait()
                release.set()
                faults = factory.sockets[0].server_to_client
                await faults.held.wait()
                assert faults.held_count == 1
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
                faults.release()
                transport._request_timeout_seconds = None
                assert await transport.request("resilience.fast") == "ok"
                assert await transport.request("resilience.fast") == "ok"
                assert not transport.closed.done()
        assert not asyncio.all_tasks() - baseline


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"id": "unknown", "result": 1}, id="string-id"),
        pytest.param({"id": True, "result": 1}, id="boolean-id"),
        pytest.param({"id": 999}, id="missing-outcome"),
        pytest.param(
            {"id": 999, "result": 1, "error": {"code": -1, "message": "bad"}},
            id="result-and-error",
        ),
        pytest.param({"id": 999, "error": "bad"}, id="non-object-error"),
        pytest.param(
            {"id": 999, "error": {"code": "bad", "message": "bad"}},
            id="non-integer-error-code",
        ),
    ],
)
async def test_malformed_unknown_responses_still_fail_pending_calls(
    websocket_runtime: ModuleType, payload: dict[str, Any]
) -> None:
    async with asyncio.timeout(10):
        socket = ControlledSocket()
        transport = websocket_runtime.WebSocketTransport(
            socket, request_timeout_seconds=None
        )
        pending = asyncio.create_task(transport.request("pending"))
        await socket.sent.get()
        socket.inbox.put_nowait(json.dumps({"jsonrpc": "2.0", **payload}))
        with pytest.raises(websocket_runtime.WebSocketTransportError):
            await pending
        assert isinstance(
            await transport.closed, websocket_runtime.WebSocketTransportError
        )
        assert not transport._pending


async def test_blocked_send_is_inside_request_timeout_and_retires_transport(
    websocket_runtime: ModuleType,
) -> None:
    socket = ControlledSocket()
    socket.send_gate.clear()
    transport = websocket_runtime.WebSocketTransport(socket, request_timeout_seconds=0)
    with pytest.raises(websocket_runtime.WebSocketTransportError, match="timed out"):
        async with asyncio.timeout(1):
            await transport.request("blocked")
    assert socket.closed
    assert not transport._pending
    assert transport._reader.done()
    assert isinstance(await transport.closed, websocket_runtime.WebSocketTransportError)


async def test_cancel_during_send_preserves_cancellation_and_retires_transport(
    websocket_runtime: ModuleType,
) -> None:
    async with asyncio.timeout(10):
        socket = ControlledSocket()
        socket.send_gate.clear()
        transport = websocket_runtime.WebSocketTransport(
            socket, request_timeout_seconds=None
        )
        request = asyncio.create_task(transport.request("blocked"))
        await socket.sent.get()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert socket.closed
        assert not transport._pending
        assert transport._reader.done()


async def test_deep_json_fails_all_client_calls_without_leaked_futures(
    websocket_runtime: ModuleType,
) -> None:
    socket = ControlledSocket()
    transport = websocket_runtime.WebSocketTransport(
        socket, request_timeout_seconds=None
    )
    calls = [asyncio.create_task(transport.request("pending")) for _ in range(2)]
    for _ in calls:
        await socket.sent.get()
    socket.inbox.put_nowait("[" * 100_000)
    outcomes = await asyncio.gather(*calls, return_exceptions=True)
    assert all(
        isinstance(e, websocket_runtime.WebSocketTransportError) for e in outcomes
    )
    assert isinstance(await transport.closed, websocket_runtime.WebSocketTransportError)
    assert not transport._pending
    assert transport._reader.done()
    assert socket.closed


@contextmanager
def restored_int_digit_limit() -> Iterator[None]:
    previous = sys.get_int_max_str_digits()
    try:
        yield
    finally:
        sys.set_int_max_str_digits(previous)


async def test_integer_digit_limit_is_a_protocol_failure_not_connection_loss(
    websocket_runtime,
):
    socket = ControlledSocket()
    transport = websocket_runtime.WebSocketTransport(
        socket, request_timeout_seconds=None
    )
    pending = asyncio.create_task(transport.request("pending"))
    async with aclosing(transport):
        with restored_int_digit_limit():
            await socket.sent.get()
            sys.set_int_max_str_digits(640)
            socket.inbox.put_nowait(
                '{"jsonrpc":"2.0","id":1,"result":' + "9" * 641 + "}"
            )
            with pytest.raises(websocket_runtime.WebSocketTransportError) as raised:
                await asyncio.wait_for(pending, 1)
            assert not isinstance(
                raised.value, websocket_runtime.WebSocketConnectionLostError
            )
            assert await transport.closed is raised.value
            assert not transport._pending


async def test_socket_reset_is_a_client_error_with_cause_and_sent_state(
    websocket_runtime,
):
    async with asyncio.timeout(10):
        broken = asyncio.Event()
        original = ConnectionResetError("connection reset")

        class Socket(ControlledSocket):
            async def recv(self):
                await broken.wait()
                raise original

        socket = Socket()
        transport = websocket_runtime.WebSocketTransport(
            socket, request_timeout_seconds=None
        )
        call = asyncio.create_task(transport.request("inflight"))
        await socket.sent.get()
        broken.set()
        with pytest.raises(websocket_runtime.WebSocketError) as raised:
            await call
        assert isinstance(raised.value, websocket_runtime.WebSocketConnectionLostError)
        assert raised.value.sent is True
        assert raised.value.__cause__ is original
        closed = await transport.closed
        assert isinstance(closed, websocket_runtime.WebSocketConnectionLostError)
        assert closed.__cause__ is original
        with pytest.raises(websocket_runtime.WebSocketConnectionLostError) as unsent:
            await transport.request("never sent")
        assert unsent.value.sent is False
        assert socket.sent.empty()
        assert not transport._pending


async def test_send_that_delivers_then_raises_is_never_classified_unsent(
    websocket_runtime,
):
    original = ConnectionResetError("failed after delivery")

    class Socket(ControlledSocket):
        async def send(self, message):
            await super().send(message)
            raise original

    socket = Socket()
    transport = websocket_runtime.WebSocketTransport(
        socket, request_timeout_seconds=None
    )
    with pytest.raises(websocket_runtime.WebSocketError) as raised:
        await transport.request("delivered")
    assert isinstance(raised.value, websocket_runtime.WebSocketConnectionLostError)
    assert raised.value.sent is True
    assert raised.value.__cause__ is original
    assert (await socket.sent.get())["method"] == "delivered"
    assert socket.closed
    assert transport._reader.done()


async def test_request_timeout_has_method_and_timeout_fields(websocket_runtime):
    socket = ControlledSocket()
    transport = websocket_runtime.WebSocketTransport(socket, request_timeout_seconds=0)
    async with aclosing(transport):
        with pytest.raises(websocket_runtime.WebSocketTransportError) as raised:
            await transport.request("slow")
        assert isinstance(raised.value, websocket_runtime.WebSocketRequestTimeoutError)
        assert raised.value.method == "slow"
        assert raised.value.timeout_seconds == 0
        assert not transport.closed.done()


async def test_unserializable_params_do_not_register_a_pending_request(
    websocket_runtime,
):
    socket = ControlledSocket()
    transport = websocket_runtime.WebSocketTransport(socket)
    async with aclosing(transport):
        with pytest.raises(websocket_runtime.WebSocketTransportError):
            await transport.request("invalid", {"value": object()})
        assert not transport._pending
        assert not transport._sent
        assert socket.sent.empty()
        assert not transport.closed.done()


@pytest.mark.parametrize(
    "status,code,permanent",
    [
        (401, None, True),
        (403, None, True),
        (404, None, True),
        (503, None, False),
        (None, 1008, True),
        (None, None, False),
    ],
)
async def test_connect_errors_preserve_handshake_classification(
    websocket_runtime, status, code, permanent
):
    from types import SimpleNamespace

    original = OSError("handshake failed")
    original.response = SimpleNamespace(status_code=status)
    original.rcvd = SimpleNamespace(code=code, reason="rejection")

    async def factory(url, **kwargs):
        raise original

    with pytest.raises(websocket_runtime.WebSocketError) as raised:
        await websocket_runtime.WebSocketTransport.open(
            "ws://test", socket_factory=factory
        )
    assert isinstance(raised.value, websocket_runtime.WebSocketConnectError)
    assert raised.value.permanent is permanent
    assert raised.value.status == status
    assert raised.value.close_code == code
    assert raised.value.__cause__ is original


async def test_served_close_preserves_code_in_requests_streams_and_closed(
    websocket_runtime,
):
    async with asyncio.timeout(10):
        from fastapi_canon import Inject
        from fastapi_canon.websockets import Connection, ConnectionClose
        from fastapi_canon.websockets.testing import InMemorySocketFactory

        router = Router(namespace="disconnect")

        @router.ws.method()
        async def fail(connection: Inject[Connection]) -> None:
            await connection.close(
                ConnectionClose.INTERNAL_ERROR, reason="server failure"
            )
            await asyncio.Event().wait()

        app = ServiceDefinition()
        app.socket("/ws", groups=[group_of(router)])
        async with InMemorySocketFactory(app_for(app)) as factory:
            transport = await websocket_runtime.WebSocketTransport.open(
                "ws://test/ws", socket_factory=factory, request_timeout_seconds=None
            )
            stream_messages = transport.stream_messages()
            listening = asyncio.create_task(anext(stream_messages))
            with pytest.raises(websocket_runtime.WebSocketError) as raised:
                await transport.request("disconnect.fail")
            assert isinstance(
                raised.value, websocket_runtime.WebSocketConnectionLostError
            )
            assert raised.value.close_code == 1011
            assert raised.value.reason == "server failure"
            assert raised.value.sent is True
            with pytest.raises(websocket_runtime.WebSocketConnectionLostError):
                await listening
            assert (await transport.closed).close_code == 1011
            await stream_messages.aclose()


async def test_simultaneous_interrupted_sends_keep_their_own_delivery_state(
    websocket_runtime,
):
    from fastapi_canon.websockets import ConnectionClose
    from fastapi_canon.websockets.testing import (
        InMemoryClientSocket,
        InMemorySocketFactory,
    )

    app = ServiceDefinition()
    app.socket("/ws", groups=[group_of(Router(namespace="pending"))])
    entered = asyncio.Queue()

    class ClientSocket(InMemoryClientSocket):
        async def send(self, message):
            entered.put_nowait(message)
            await super().send(message)

    async with InMemorySocketFactory(app_for(app)) as factory:
        socket = (await factory("ws://test/ws")).server_socket
        socket.client_to_server.block()
        transport = websocket_runtime.WebSocketTransport(
            ClientSocket(socket), request_timeout_seconds=None
        )
        calls = [
            asyncio.create_task(transport.request(name)) for name in ("one", "two")
        ]
        for _ in calls:
            await entered.get()
        await socket.close(ConnectionClose.INTERNAL_ERROR, "interrupted")
        outcomes = await asyncio.gather(*calls, return_exceptions=True)
        assert all(
            isinstance(e, websocket_runtime.WebSocketConnectionLostError)
            for e in outcomes
        )
        assert all(e.sent is True and e.close_code == 1011 for e in outcomes)
        with pytest.raises(websocket_runtime.WebSocketConnectionLostError) as unsent:
            await transport.request("never sent")
        assert unsent.value.sent is False
        await transport.closed
        assert not transport._pending
        assert not transport._sent


@pytest.mark.parametrize("phase", ["before", "after"])
async def test_application_middleware_errors_retain_identity(runtime, phase):
    original = ValueError("application middleware failed")

    class Middleware:
        @asynccontextmanager
        async def request(self, call):
            if phase == "before":
                raise original
            yield
            raise original

    core = runtime.WebSocketClientCore(StubTransport(1), middleware=[Middleware()])
    route = runtime.WebSocketRouteInfo(
        method="instrumented", result_adapter=TypeAdapter(int)
    )
    with pytest.raises(ValueError) as raised:
        await core.request(route)
    assert raised.value is original
    await core.aclose()


async def test_header_factory_errors_retain_application_exception_identity(
    websocket_runtime,
):
    original = ValueError("credential refresh failed")

    async def headers(context: object):
        raise original

    with pytest.raises(ValueError) as raised:
        await websocket_runtime.GreetingClient.connect(
            auth=auth_session(websocket_runtime, headers)
        )
    assert raised.value is original


async def test_static_transport_close_waits_for_all_and_finalizes_client(
    runtime: ModuleType,
) -> None:
    async with asyncio.timeout(10):
        started, release = asyncio.Event(), asyncio.Event()

        class Failing(StubTransport):
            async def aclose(self) -> None:
                await started.wait()
                raise OSError("close failed")

        class Blocking(StubTransport):
            async def aclose(self) -> None:
                started.set()
                await release.wait()
                await super().aclose()

        blocking = Blocking()
        core = runtime.WebSocketClientCore({"first": Failing(), "second": blocking})
        closing = asyncio.create_task(core.aclose())
        await started.wait()
        release.set()
        await closing
        assert blocking.closed == 1
        assert core.closed.done()
        await core.aclose()
        assert blocking.closed == 1


async def test_static_transport_close_preserves_caller_cancellation(
    runtime: ModuleType,
) -> None:
    async with asyncio.timeout(10):
        started, cancelled = asyncio.Event(), asyncio.Event()

        class Blocking(StubTransport):
            async def aclose(self) -> None:
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()

        core = runtime.WebSocketClientCore({"first": Blocking(), "second": Blocking()})
        closing = asyncio.create_task(core.aclose())
        await started.wait()
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing
        assert cancelled.is_set()
        assert core.closed.done()
