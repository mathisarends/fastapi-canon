import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi import Depends, FastAPI

import fastapi_canon.websockets.sessions as sessions_module
from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Inject,
    Router,
    WebSocket,
    gate,
    public,
)
from fastapi_canon.errors import ErrorConfigurationError
from fastapi_canon.testing import InMemorySocketFactory
from fastapi_canon.websockets import (
    Connection,
    ConnectionClose,
    Disconnect,
    Limits,
    Middleware,
)
from fastapi_canon.websockets.admission import PendingRequests
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.envelopes import RequestEnvelope
from fastapi_canon.websockets.errors import (
    CallErrorCode,
    InvalidParamsError,
    ProtocolDefinitionError,
    RequestCancelledError,
    RequestTimeoutError,
)
from fastapi_canon.websockets.groups import binary_stream
from fastapi_canon.websockets.options import ServeOptions
from fastapi_canon.websockets.testing import HandshakeRejected
from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websockets import CamelModel, app_for
from tests.unit.websockets.deadlines import ControlledDeadlines
from tests.unit.websockets.tasks import TrackedApp, blocked_writes, released, serve
from tests.unit.websockets.testing import (
    InMemorySocket,
    WebSocketTestClient,
    refused_handshake,
)


class DeadlineRecorder(Middleware):
    def __init__(self):
        self.started = asyncio.Queue()
        self.finished = asyncio.Queue()

    @asynccontextmanager
    async def request(self, scope):
        self.started.put_nowait(scope)
        try:
            yield
        finally:
            self.finished.put_nowait(scope)


def deadline_request(request_id, method="deadlines.work"):
    return {"jsonrpc": "2.0", "id": request_id, "method": method}


def cancel_notification(request_id):
    return {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": request_id}}


@asynccontextmanager
async def deadline_socket(app, socket=None, options=None):
    socket = socket or InMemorySocket("/ws")
    serving = asyncio.create_task(serve(app, socket, options))
    try:
        async with asyncio.timeout(2):
            yield socket, serving
    finally:
        await socket.client_disconnect()
        await asyncio.wait_for(serving, 1)


@pytest.fixture
def pending_capacities(monkeypatch):
    capacities = []
    original = sessions_module.PendingRequests

    def capture(limit):
        result = original(limit)
        capacities.append(result)
        return result

    monkeypatch.setattr(sessions_module, "PendingRequests", capture)
    return capacities


async def fail_request(socket, serving, release):
    release.set()
    await socket.client_receive()


async def disconnect_client(socket, serving, release):
    await socket.client_disconnect()
    await serving


async def shut_down_server(socket, serving, release):
    serving.cancel()
    with pytest.raises(asyncio.CancelledError):
        await serving


async def test_hung_calls_expire_including_queued_batch_item_and_release_capacity(
    monkeypatch,
):
    clock = ControlledDeadlines(monkeypatch)
    entered = asyncio.Queue()
    finished = []
    recorder = DeadlineRecorder()
    channel = Router(requires=public, namespace="deadlines")

    @channel.ws.method()
    async def work() -> None:
        entered.put_nowait(None)
        try:
            await asyncio.Future()
        finally:
            finished.append(True)

    @channel.ws.method(timeout_seconds=None)
    async def ping() -> str:
        return "pong"

    app = ServiceDefinition(
        limits=Limits(
            max_concurrency=2, max_pending_requests=3, request_timeout_seconds=5
        ),
        middleware=[recorder],
    )
    app.socket("/ws", groups=[group_of(channel)])
    async with deadline_socket(app) as (socket, _):
        await socket.client_send(json.dumps([deadline_request(i) for i in (1, 2, 3)]))
        timers = [await clock.next() for _ in range(3)]
        await entered.get()
        await entered.get()
        for _, waiting in reversed(timers):
            clock.expire(waiting)
        response = json.loads(await socket.client_receive())
        assert [r["id"] for r in response] == [1, 2, 3]
        assert all(r["error"]["data"]["code"] == "request_timeout" for r in response)
        assert all(r["error"]["code"] == CallErrorCode.SERVER_ERROR for r in response)
        assert finished == [True, True]
        assert entered.empty()
        for _ in range(3):
            scope = await recorder.finished.get()
            assert isinstance(scope.outcome.error, RequestTimeoutError)
            assert not scope.outcome.cancelled
        await socket.client_send(json.dumps(deadline_request(4, "deadlines.ping")))
        assert json.loads(await socket.client_receive())["result"] == "pong"


async def test_cancel_bypasses_saturated_slots_preserves_id_types_and_cleans_scopes():
    entered = asyncio.Event()
    stopped = asyncio.Event()
    exits = []
    recorder = DeadlineRecorder()

    class Resolver:
        @asynccontextmanager
        async def enter_scope(self):
            try:
                yield self
            finally:
                exits.append(True)

        async def resolve(self, dependency):
            return "dependency"

    channel = Router(requires=public, namespace="deadlines")

    @channel.ws.method()
    async def work(value: Inject[str]) -> None:
        assert value == "dependency"
        entered.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            stopped.set()
            raise

    @channel.ws.method()
    async def ping() -> str:
        return "pong"

    app = ServiceDefinition(
        limits=Limits(max_concurrency=1, max_pending_requests=2),
        middleware=[recorder],
    )
    app.socket("/ws", groups=[group_of(channel)])
    async with (
        asyncio.timeout(10),
        deadline_socket(app, options=ServeOptions(resolver=Resolver())) as (socket, _),
    ):
        await socket.client_send(json.dumps(deadline_request(1)))
        await entered.wait()
        await socket.client_send(json.dumps(deadline_request("1")))
        await recorder.started.get()
        await recorder.started.get()
        await socket.client_send(json.dumps(cancel_notification("unknown")))
        await socket.client_send(json.dumps(deadline_request(9, "deadlines.ping")))
        rejection = json.loads(await socket.client_receive())
        assert rejection["error"]["data"]["code"] == "pending_limit"
        await socket.client_send(json.dumps(cancel_notification("1")))
        queued = json.loads(await socket.client_receive())
        assert queued["id"] == "1"
        assert queued["error"]["code"] == -32800
        assert queued["error"]["data"]["code"] == "request_cancelled"
        assert not stopped.is_set()
        await socket.client_send(json.dumps(cancel_notification(1)))
        running = json.loads(await socket.client_receive())
        assert running["id"] == 1 and type(running["id"]) is int
        assert running["error"]["data"]["code"] == "request_cancelled"
        assert stopped.is_set()
        assert exits == [True]
        scopes = [await recorder.finished.get() for _ in range(3)]
        cancelled = [
            s for s in scopes if isinstance(s.outcome.error, RequestCancelledError)
        ]
        assert len(cancelled) == 2
        assert all(s.outcome.cancelled for s in cancelled)
        await socket.client_send(json.dumps(cancel_notification(1)))
        await socket.client_send(json.dumps(deadline_request(10, "deadlines.ping")))
        assert json.loads(await socket.client_receive())["result"] == "pong"


async def test_same_batch_cancel_before_task_start_keeps_one_batch_response():
    channel = Router(requires=public, namespace="deadlines")

    @channel.ws.method()
    async def work() -> None:
        pytest.fail("Cancelled before the invocation starts")

    @channel.ws.method()
    async def ping() -> str:
        return "pong"

    app = ServiceDefinition(limits=Limits(max_pending_requests=2))
    app.socket("/ws", groups=[group_of(channel)])
    async with deadline_socket(app) as (socket, _):
        await socket.client_send(
            json.dumps(
                [
                    deadline_request(1),
                    cancel_notification(1),
                    deadline_request(2, "deadlines.ping"),
                    {**cancel_notification(2), "id": 3},
                    cancel_notification("unknown"),
                ]
            )
        )
        response = json.loads(await socket.client_receive())
        assert [r["id"] for r in response] == [1, 2, 3]
        assert response[0]["error"]["data"]["code"] == "request_cancelled"
        assert response[1]["result"] == "pong"
        assert response[2]["error"]["data"]["code"] == "invalid_request"


@pytest.mark.parametrize(
    "invalid",
    [
        pytest.param({"params": {"id": True}}, id="boolean-id"),
        pytest.param({"params": {"id": None}}, id="null-id"),
        pytest.param({"params": {"id": []}}, id="list-id"),
        pytest.param({"params": {"id": 1, "extra": True}}, id="extra-param"),
        pytest.param({"params": [1]}, id="positional-params"),
        pytest.param({"jsonrpc": "1.0"}, id="wrong-version"),
        pytest.param({"extra": True}, id="extra-member"),
    ],
)
async def test_malformed_cancel_notifications_do_not_cancel_work(invalid):
    async with asyncio.timeout(10):
        entered, release = asyncio.Event(), asyncio.Event()
        channel = Router(requires=public, namespace="deadlines")

        @channel.ws.method()
        async def work() -> str:
            entered.set()
            await release.wait()
            return "completed"

        app = ServiceDefinition(limits=Limits(max_pending_requests=1))
        app.socket("/ws", groups=[group_of(channel)])
        async with deadline_socket(app) as (socket, _):
            await socket.client_send(json.dumps(deadline_request(1)))
            await entered.wait()
            await socket.client_send(json.dumps({**cancel_notification(1), **invalid}))
            await socket.client_send(json.dumps(deadline_request(2)))
            assert (
                json.loads(await socket.client_receive())["error"]["data"]["code"]
                == "pending_limit"
            )
            release.set()
            assert json.loads(await socket.client_receive())["result"] == "completed"


def blocking_deadlines(entered, stopped):
    channel = Router(requires=public, namespace="deadlines")

    @channel.ws.method()
    async def work() -> None:
        entered.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    app = ServiceDefinition()
    app.socket("/ws", groups=[group_of(channel)])
    return app


async def test_duplicate_in_flight_id_closes_and_stops_the_original():
    async with asyncio.timeout(10):
        entered, stopped = asyncio.Event(), asyncio.Event()
        app = blocking_deadlines(entered, stopped)
        async with deadline_socket(app) as (socket, serving):
            await socket.client_send(json.dumps(deadline_request(1)))
            await entered.wait()
            await socket.client_send(json.dumps(deadline_request(1)))
            await serving
            assert socket.closed == (
                ConnectionClose.PROTOCOL_ERROR,
                "Duplicate in-flight request id",
            )
            assert stopped.is_set()


async def test_duplicate_ids_in_one_batch_close_the_connection():
    async with asyncio.timeout(10):
        app = blocking_deadlines(asyncio.Event(), asyncio.Event())
        async with deadline_socket(app) as (socket, serving):
            await socket.client_send(
                json.dumps([deadline_request(1), deadline_request(1)])
            )
            await serving
            assert socket.closed == (
                ConnectionClose.PROTOCOL_ERROR,
                "Duplicate in-flight request id",
            )


@pytest.mark.parametrize(
    "invalid",
    ["42", "{", "[]", '{"jsonrpc":"2.0","id":42,"method":"$/ping"}'],
)
async def test_cancel_is_processed_while_writer_and_outgoing_queue_are_full(invalid):
    async with asyncio.timeout(10):
        entered, stopped = asyncio.Event(), asyncio.Event()
        recorder = DeadlineRecorder()
        channel = Router(requires=public, namespace="deadlines")

        @channel.ws.method()
        async def work() -> None:
            entered.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        app = ServiceDefinition(
            limits=Limits(max_pending_requests=2, max_queue_size=1),
            middleware=[recorder],
        )
        app.socket("/ws", groups=[group_of(channel)])
        with blocked_writes() as faults:
            socket = InMemorySocket("/ws", server_to_client=faults)
            async with deadline_socket(app, socket) as (socket, _):
                await socket.client_send(json.dumps(deadline_request(1)))
                await entered.wait()
                await socket.client_send(invalid)
                await faults.blocked.wait()
                if "$/ping" not in invalid:
                    await recorder.finished.get()
                await socket.client_send(invalid)
                if "$/ping" not in invalid:
                    await recorder.finished.get()
                await asyncio.sleep(0)
                if "$/ping" in invalid:
                    await socket.client_send(invalid)
                await socket.client_send(json.dumps(cancel_notification(1)))
                await stopped.wait()
                faults.unblock()


@pytest.mark.parametrize("phase", ["enter", "exit"])
@pytest.mark.parametrize("ending", ["deadline", "cancel"])
async def test_middleware_interruption_returns_and_observes_failure(
    monkeypatch, phase, ending
):
    async with asyncio.timeout(10):
        clock = ControlledDeadlines(monkeypatch)
        entered = asyncio.Event()
        recorder = DeadlineRecorder()

        class Blocking(Middleware):
            @asynccontextmanager
            async def request(self, scope):
                if phase == "enter":
                    entered.set()
                    await asyncio.Future()
                yield
                if phase == "exit":
                    entered.set()
                    await asyncio.Future()

        channel = Router(requires=public, namespace="deadlines")

        @channel.ws.method()
        async def work() -> int:
            assert phase != "enter"
            return 42

        app = ServiceDefinition(
            middleware=[recorder, Blocking()],
            limits=Limits(request_timeout_seconds=5),
        )
        app.socket("/ws", groups=[group_of(channel)])
        async with deadline_socket(app) as (socket, _):
            await socket.client_send(json.dumps(deadline_request(1)))
            await entered.wait()
            _, waiting = await clock.next()
            if ending == "deadline":
                clock.expire(waiting)
            else:
                await socket.client_send(json.dumps(cancel_notification(1)))
            response = json.loads(await socket.client_receive())
            scope = await recorder.finished.get()
            expected = (
                "request_timeout" if ending == "deadline" else "request_cancelled"
            )
            assert response["error"]["data"]["code"] == expected
            assert scope.outcome.response.model_dump() == response
            assert scope.outcome.error.code == expected
            assert scope.outcome.cancelled is (ending == "cancel")
            assert scope.outcome.duration_seconds > 0


async def test_boolean_batch_id_cannot_alias_a_valid_request_id():
    channel = Router(requires=public, namespace="deadlines")
    executions = []

    @channel.ws.method()
    async def work() -> int:
        executions.append(True)
        return 42

    app = ServiceDefinition()
    app.socket("/ws", groups=[group_of(channel)])
    async with deadline_socket(app) as (socket, _):
        await socket.client_send(
            json.dumps([deadline_request(request_id=True), deadline_request(1)])
        )
        invalid, valid = json.loads(await socket.client_receive())
        assert invalid["id"] is None
        assert invalid["error"]["code"] == -32600
        assert valid == {"jsonrpc": "2.0", "id": 1, "result": 42}
        assert executions == [True]


async def test_response_frames_from_the_client_are_invalid_requests():
    channel = Router(requires=public, namespace="deadlines")

    @channel.ws.method()
    async def work() -> int:
        return 42

    app = ServiceDefinition()
    app.socket("/ws", groups=[group_of(channel)])
    async with deadline_socket(app) as (socket, _):
        await socket.client_send(
            json.dumps({"jsonrpc": "2.0", "id": "server:1", "result": True})
        )
        invalid = json.loads(await socket.client_receive())
        assert invalid["error"]["code"] == -32600
        await socket.client_send(json.dumps(deadline_request(1)))
        assert json.loads(await socket.client_receive())["result"] == 42


@pytest.mark.parametrize(
    "end",
    [
        pytest.param(disconnect_client, id="disconnect"),
        pytest.param(shut_down_server, id="shutdown"),
    ],
)
async def test_shutdown_cancellation_releases_admission_without_cancelled_responses(
    pending_capacities, end
):
    async with asyncio.timeout(10):
        before = asyncio.all_tasks()
        entered, stopped, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        recorder = DeadlineRecorder()
        channel = Router(requires=public, namespace="deadlines")

        @channel.ws.method()
        async def work() -> None:
            entered.set()
            try:
                await release.wait()
            finally:
                stopped.set()

        app = ServiceDefinition(middleware=[recorder])
        app.socket("/ws", groups=[group_of(channel)])
        socket = InMemorySocket("/ws")
        serving = asyncio.create_task(serve(app, socket))
        await socket.client_send(json.dumps(deadline_request(1)))
        await asyncio.wait_for(entered.wait(), 1)
        await end(socket, serving, release)
        assert stopped.is_set()
        scope = await recorder.finished.get()
        assert scope.outcome.cancelled
        assert isinstance(scope.outcome.error, asyncio.CancelledError)
        assert scope.outcome.response is None
        assert pending_capacities[0].count == 0
        assert not asyncio.all_tasks() - before


class Params(CamelModel):
    value: str


channel = Router(requires=public, namespace="demo")
connections = []


class Instrumentation(Middleware):
    def __init__(self) -> None:
        self.closed = []
        self.opened = []
        self.started = []
        self.slow = []

    @asynccontextmanager
    async def request(self, scope):
        self.started.append(scope.request)
        yield

    async def connection_opened(self, connection) -> None:
        self.opened.append(connection)

    async def slow_consumer_closed(self, connection) -> None:
        self.slow.append(connection)

    @asynccontextmanager
    async def connection(self, scope):
        try:
            yield
        finally:
            self.closed.append(scope)


instrumentation = Instrumentation()


@channel.ws.method()
async def echo(params: Params, connection: Inject[Connection]) -> Params:
    connections.append(connection)
    return params


def demo_service(**options) -> ServiceDefinition:
    result = ServiceDefinition(middleware=[instrumentation], **options)
    result.socket("/ws", groups=[group_of(channel)])
    return result


service = demo_service()


async def test_request_and_connection_context() -> None:
    connections.clear()
    instrumentation.closed.clear()
    instrumentation.opened.clear()
    instrumentation.started.clear()
    async with WebSocketTestClient(
        app_for(service), "/ws", headers={"Authorization": "x"}
    ) as client:
        assert await client.request("demo.echo", {"value": "yes"}) == {"value": "yes"}
    assert connections[0].headers["authorization"] == "x"
    assert connections[0].closed
    assert connections[0].close_code == ConnectionClose.NORMAL
    assert connections[0].close_reason == ""
    assert instrumentation.closed[0].connection is connections[0]
    assert instrumentation.closed[0].outcome.close_code == ConnectionClose.NORMAL
    assert instrumentation.closed[0].outcome.duration_seconds >= 0
    assert instrumentation.opened == connections
    assert instrumentation.started[0].connection is connections[0]


async def test_client_close_information_is_exposed_on_the_connection() -> None:
    connections.clear()
    instrumentation.closed.clear()
    async with WebSocketTestClient(app_for(service), "/ws") as client:
        await client.request("demo.echo", {"value": "yes"})
        await client.socket.client_disconnect(1001, "Going away")

    assert connections[0].close_code == ConnectionClose.SHUTDOWN
    assert connections[0].raw_close_code == 1001
    assert connections[0].close_reason == "Going away"
    assert instrumentation.closed[0].connection.close_reason == "Going away"


async def test_binary_stream() -> None:
    streams = Router(namespace="streams")

    class StreamMetrics(Middleware):
        def __init__(self) -> None:
            self.sent: list[int] = []

        async def stream_frame_sent(self, connection: Connection, size: int) -> None:
            assert connection.path == "/frames"
            self.sent.append(size)

    @binary_stream(group_of(streams))
    async def frames() -> AsyncIterator[bytes]:
        yield b"one"

    stream_metrics = StreamMetrics()
    mounted_service = ServiceDefinition(middleware=[stream_metrics])
    mounted_service.stream("/frames", frames)
    async with (
        asyncio.timeout(10),
        WebSocketTestClient(app_for(mounted_service), "/frames") as client,
    ):
        assert await client.next_frame() == b"one"
        assert await client.closed() == (ConnectionClose.NORMAL, "")
    assert stream_metrics.sent == [3]


async def test_unsupported_subprotocol_is_rejected_before_acceptance() -> None:
    mounted_service = ServiceDefinition()
    mounted_service.socket("/ws", groups=[group_of(channel)], subprotocol="ws.v2")

    refused = await refused_handshake(
        app_for(mounted_service), "/ws", subprotocols=("ws.v1",)
    )

    assert refused.status_code == 400
    assert refused.close_code == 1008
    assert refused.problem.detail == "Unsupported subprotocol"


async def test_socket_path_model_is_validated_and_injected() -> None:
    class RoomPath(CamelModel):
        room_id: UUID

    room = Router(requires=public, namespace="room")

    @room.ws.method()
    async def get(path: Inject[RoomPath]) -> str:
        return str(path.room_id)

    mounted_service = ServiceDefinition()
    mounted_service.socket(
        "/rooms/{room_id}", groups=[group_of(room)], path_model=RoomPath
    )
    value = "bc1560c4-68c2-471f-b2f7-2ef3e6cc87bd"

    app = app_for(mounted_service)
    async with WebSocketTestClient(app, f"/rooms/{value}") as client:
        assert await client.request("room.get") == value

    refused = await refused_handshake(app, "/rooms/invalid")
    assert refused.status_code == 404
    assert refused.problem.detail == "Invalid path variable"


def test_socket_path_model_fields_must_match_template() -> None:
    class WrongPath(CamelModel):
        other: UUID

    mounted_service = ServiceDefinition()
    with pytest.raises(ProtocolDefinitionError, match="must match path variables"):
        mounted_service.socket(
            "/rooms/{room_id}", groups=[group_of(channel)], path_model=WrongPath
        )


def test_unknown_peer_close_code_is_preserved_separately() -> None:
    error = Disconnect(4321, "custom")
    assert error.code == ConnectionClose.OTHER
    assert error.raw_close_code == 4321


@pytest.mark.parametrize("frame", ["{", "[" * 100_000], ids=["syntax", "deep"])
async def test_parse_error_is_answered_and_connection_remains_usable(frame, caplog):
    async with asyncio.timeout(10):
        caplog.set_level(logging.DEBUG, logger="fastapi_canon.websockets")
        socket = InMemorySocket("/ws")
        task = asyncio.create_task(serve(service, socket))
        await asyncio.sleep(0)

        await socket.client_send(frame)
        failure = json.loads(await socket.client_receive())
        await socket.client_send(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "demo.echo",
                    "params": {"value": "still open"},
                }
            )
        )
        success = json.loads(await socket.client_receive())
        await socket.client_disconnect()
        await task

        assert failure["id"] is None
        assert failure["error"]["code"] == CallErrorCode.PARSE_ERROR
        assert success == {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"value": "still open"},
        }
        assert not [
            record for record in caplog.records if record.levelno >= logging.ERROR
        ]


@pytest.mark.parametrize("timeout", [0, -1, True, float("nan"), float("inf"), "5"])
def test_request_timeout_limit_requires_positive_finite_seconds(timeout):
    with pytest.raises(ValueError, match="request_timeout"):
        Limits(request_timeout_seconds=timeout)


async def test_pending_rejection_logs_are_bounded_even_at_debug(caplog) -> None:
    async with asyncio.timeout(10):
        caplog.set_level(logging.DEBUG, logger="fastapi_canon.websockets")
        entered, release = asyncio.Event(), asyncio.Event()
        channel = Router(requires=public, namespace="flood")
        finished = []

        class Instrumentation(Middleware):
            @asynccontextmanager
            async def request(self, scope):
                try:
                    yield
                finally:
                    finished.append(scope.outcome)

        @channel.ws.method()
        async def wait() -> None:
            entered.set()
            await release.wait()

        app = ServiceDefinition(
            middleware=[Instrumentation()], limits=Limits(max_pending_requests=1)
        )
        app.socket("/ws", groups=[group_of(channel)])
        async with deadline_socket(app) as (socket, _), released(release):
            await socket.client_send(
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "flood.wait"})
            )
            await entered.wait()
            for request_id in range(2, 62):
                await socket.client_send(
                    json.dumps(
                        {"jsonrpc": "2.0", "id": request_id, "method": "flood.wait"}
                    )
                )
            for _ in range(60):
                response = json.loads(await socket.client_receive())
                assert response["error"]["data"]["code"] == "pending_limit"
            release.set()
            assert json.loads(await socket.client_receive())["id"] == 1
        records = [r for r in caplog.records if "max_pending_requests" in r.message]
        assert len(records) == 2
        assert [r.levelno for r in records] == [logging.WARNING, logging.DEBUG]
        assert "60" in records[-1].message
        assert (
            len([c for c in finished if c.response and hasattr(c.response, "error")])
            == 60
        )


async def test_requests_beyond_the_pending_limit_are_rejected() -> None:
    async with asyncio.timeout(10):
        pending = Router(requires=public, namespace="pending")
        release = asyncio.Event()

        @pending.ws.method()
        async def wait(params: Params) -> Params:
            await release.wait()
            return params

        pending_service = ServiceDefinition(
            limits=Limits(max_concurrency=1, max_pending_requests=2)
        )
        pending_service.socket("/ws", groups=[group_of(pending)])
        socket = InMemorySocket("/ws")
        task = asyncio.create_task(serve(pending_service, socket))
        await asyncio.sleep(0)

        for request_id in (1, 2, 3):
            await socket.client_send(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "pending.wait",
                        "params": {"value": str(request_id)},
                    }
                )
            )
        rejected = json.loads(await asyncio.wait_for(socket.client_receive(), 1))
        release.set()
        answered = [
            json.loads(await asyncio.wait_for(socket.client_receive(), 1))
            for _ in range(2)
        ]
        await socket.client_disconnect()
        await task

        assert rejected["id"] == 3
        assert rejected["error"]["message"] == "Too many pending requests"
        assert sorted(item["id"] for item in answered) == [1, 2]


async def test_batches_reserve_capacity_per_item_and_preserve_response_shape():
    async with asyncio.timeout(10):
        release = asyncio.Event()
        started = asyncio.Queue()
        channel = Router(requires=public, namespace="capacity")

        @channel.ws.method()
        async def wait(params: Params) -> Params:
            started.put_nowait(params.value)
            await release.wait()
            return params

        app = ServiceDefinition(
            limits=Limits(max_concurrency=2, max_pending_requests=2)
        )
        app.socket("/ws", groups=[group_of(channel)])

        def request(value, request_id=None):
            message = {
                "jsonrpc": "2.0",
                "method": "capacity.wait",
                "params": {"value": value},
            }
            if request_id is not None:
                message["id"] = request_id
            return message

        async with deadline_socket(app) as (socket, _), released(release):
            await socket.client_send(
                json.dumps(
                    [request("first", 1), request("notification"), request("excess", 2)]
                )
            )
            async with asyncio.timeout(1):
                assert {await started.get(), await started.get()} == {
                    "first",
                    "notification",
                }
                await socket.client_send(json.dumps(request("single", 3)))
                rejected = json.loads(await socket.client_receive())
                assert rejected["id"] == 3
                assert rejected["error"]["data"]["code"] == "pending_limit"
                await socket.client_send(
                    json.dumps([request("batch", 4), request("dropped"), 42])
                )
                batch = json.loads(await socket.client_receive())
                assert isinstance(batch, list)
                assert [r["id"] for r in batch] == [4, None]
                assert batch[0]["error"]["data"]["code"] == "pending_limit"
                assert batch[1]["error"]["data"]["code"] == "invalid_request"
            release.set()
            batch = json.loads(await socket.client_receive())
            assert [r["id"] for r in batch] == [1, 2]
            assert batch[0]["result"] == {"value": "first"}
            assert batch[1]["error"]["data"]["code"] == "pending_limit"
            await socket.client_send(json.dumps(request("after", 5)))
            assert json.loads(await socket.client_receive())["result"] == {
                "value": "after"
            }
            assert started.qsize() == 1


@pytest.mark.parametrize(
    "frame",
    [
        pytest.param([], id="empty"),
        pytest.param([42], id="non-object-member"),
        pytest.param([[{"id": 1}]], id="nested-batch"),
        pytest.param([None] * 33, id="too-many-members"),
    ],
)
async def test_invalid_batches_do_not_consume_admission_or_create_nested_batches(frame):
    async with asyncio.timeout(10):
        async with deadline_socket(service) as (socket, _):
            await socket.client_send(json.dumps(frame))
            response = json.loads(await socket.client_receive())
            failures = response if isinstance(response, list) else [response]
            assert all(
                f["error"]["data"]["code"] == "invalid_request" for f in failures
            )
            await socket.client_send(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "demo.echo",
                        "params": {"value": "ok"},
                    }
                )
            )
            assert json.loads(await socket.client_receive())["result"] == {
                "value": "ok"
            }


@pytest.mark.parametrize(
    ("error", "responses"),
    [
        pytest.param(None, 1, id="success"),
        pytest.param(InvalidParamsError(message="controlled failure"), 1, id="failure"),
        pytest.param(asyncio.CancelledError(), 0, id="cancel"),
    ],
)
async def test_item_capacity_is_released_after_every_outcome(
    pending_capacities, error, responses
):
    async with asyncio.timeout(10):
        entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        channel = Router(requires=public, namespace="release")

        @channel.ws.method()
        async def work() -> None:
            entered.set()
            try:
                await release.wait()
                if error is not None:
                    raise error
            finally:
                finished.set()

        @channel.ws.method()
        async def ready() -> str:
            return "ok"

        app = ServiceDefinition(limits=Limits(max_pending_requests=1))
        app.socket("/ws", groups=[group_of(channel)])
        async with deadline_socket(app) as (socket, _), released(release):
            await socket.client_send(json.dumps([deadline_request(1, "release.work")]))
            await entered.wait()
            assert pending_capacities[0].count == 1
            release.set()
            await finished.wait()
            for _ in range(responses):
                await socket.client_receive()
            async with asyncio.timeout(1):
                while pending_capacities[0].count:
                    await asyncio.sleep(0)
            await socket.client_send(json.dumps(deadline_request(2, "release.ready")))
            assert json.loads(await socket.client_receive())["result"] == "ok"
        assert finished.is_set()
        assert pending_capacities[0].count == 0


async def test_item_capacity_is_released_after_disconnect(pending_capacities):
    async with asyncio.timeout(10):
        entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        channel = Router(requires=public, namespace="release")

        @channel.ws.method()
        async def work() -> None:
            entered.set()
            try:
                await release.wait()
            finally:
                finished.set()

        app = ServiceDefinition(limits=Limits(max_pending_requests=1))
        app.socket("/ws", groups=[group_of(channel)])
        async with deadline_socket(app) as (socket, serving), released(release):
            await socket.client_send(json.dumps([deadline_request(1, "release.work")]))
            await entered.wait()
            assert pending_capacities[0].count == 1
            await disconnect_client(socket, serving, release)
        assert finished.is_set()
        assert pending_capacities[0].count == 0


def test_reservation_release_is_idempotent_and_never_negative():
    capacity = PendingRequests(1)
    reservation = capacity.reserve()
    assert reservation is not None
    assert capacity.reserve() is None
    capacity.release(reservation)
    capacity.release(reservation)
    assert capacity.count == 0
    assert capacity.reserve() is not None


@pytest.mark.parametrize(
    "end",
    [
        pytest.param(fail_request, id="failure"),
        pytest.param(disconnect_client, id="disconnect"),
        pytest.param(shut_down_server, id="shutdown"),
    ],
)
async def test_documented_shared_capacity_releases_worker_permits(end):
    async with asyncio.timeout(10):
        guide = (
            Path(__file__).parents[3] / "docs/websockets/01-methods-and-namespaces.md"
        ).read_text(encoding="utf-8")
        snippet = guide.split("## Capacity across connections", 1)[1].split(
            "```python", 1
        )[1]
        namespace = {}
        exec(snippet.split("```", 1)[0], namespace)
        queued = asyncio.Event()

        class Capacity(namespace["SharedCapacity"]):
            @asynccontextmanager
            async def request(self, scope):
                if scope.request.request_id == 2:
                    queued.set()
                async with super().request(scope):
                    yield

        capacity = Capacity(connections=2, requests=1)
        started = asyncio.Queue()
        release = asyncio.Event()
        router = Router(
            namespace="shared",
            dependencies=[Depends(capacity.connection_slot)],
            raises=[namespace["capacity_reached"]],
            websocket=WebSocket("/ws", requires=public, middleware=[capacity]),
        )

        @router.ws.method(requires=public)
        async def wait(params: Params) -> None:
            started.put_nowait(params.value)
            await release.wait()
            raise InvalidParamsError(message="controlled failure")

        feature = Feature(name="shared", routers=[router])
        app = TrackedApp(
            Composition(websocket=WebSocket(requires=public), features=[feature]).build(
                FastAPI()
            )
        )
        async with InMemorySocketFactory(app) as factory, released(release):
            for i in (1, 2):
                client = await factory("ws://test/ws")
                await client.send(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": i,
                            "method": "shared.wait",
                            "params": {"value": str(i)},
                        }
                    )
                )
                if i == 1:
                    assert await started.get() == "1"
                else:
                    await queued.wait()
            assert capacity.active_connections == 2
            assert capacity.active_requests == 1
            assert started.empty()
            with pytest.raises(HandshakeRejected) as refused:
                await factory("ws://test/ws")
            assert refused.value.status_code == 503
            assert refused.value.reason == "capacity_reached"
            assert capacity.active_connections == 2
            await end(factory.sockets[0], app.tasks[0], release)
            assert await started.get() == "2"
        assert capacity.active_connections == 0
        assert capacity.active_requests == 0


async def test_writer_failure_closes_connection_and_finishes_middleware() -> None:
    class FailingSocket(InMemorySocket):
        async def send(self, message: str) -> None:
            raise RuntimeError("send failed")

    instrumentation.closed.clear()
    socket = FailingSocket("/ws")
    task = asyncio.create_task(serve(service, socket))
    await socket.client_send(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "demo.echo",
                "params": {"value": "x"},
            }
        )
    )
    await asyncio.wait_for(task, 1)

    assert socket.closed == (ConnectionClose.INTERNAL_ERROR, "internal_error")
    assert (
        instrumentation.closed[-1].outcome.close_code == ConnectionClose.INTERNAL_ERROR
    )


async def test_reader_failure_is_logged_and_closes_the_connection(caplog) -> None:
    class FailingSocket(InMemorySocket):
        async def receive(self) -> str | bytes:
            raise RuntimeError("receive failed")

    socket = FailingSocket("/ws")
    await asyncio.wait_for(serve(service, socket), 1)

    assert socket.closed == (ConnectionClose.INTERNAL_ERROR, "internal_error")
    assert "RuntimeError: receive failed" in caplog.text


async def test_unserializable_result_is_logged_and_closes_the_connection(
    caplog,
) -> None:
    channel = Router(requires=public, namespace="demo")

    @channel.ws.method()
    async def broken() -> Any:
        return object()

    definition = ServiceDefinition()
    definition.socket("/ws", groups=[group_of(channel)])
    socket = InMemorySocket("/ws")
    task = asyncio.create_task(serve(definition, socket))
    await socket.client_send(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "demo.broken"})
    )
    await asyncio.wait_for(task, 1)

    assert socket.closed == (ConnectionClose.INTERNAL_ERROR, "internal_error")
    assert "PydanticSerializationError" in caplog.text


async def test_slow_socket_send_closes_with_policy_violation() -> None:
    instrumentation.slow.clear()

    class SlowSocket(InMemorySocket):
        async def send(self, message: str) -> None:
            await asyncio.Event().wait()

    socket = SlowSocket("/ws")
    limited = demo_service(limits=Limits(send_timeout_seconds=0.01))
    task = asyncio.create_task(serve(limited, socket))
    await socket.client_send(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "demo.echo",
                "params": {"value": "x"},
            }
        )
    )
    await asyncio.wait_for(task, 1)

    assert socket.closed == (ConnectionClose.POLICY_VIOLATION, "Client too slow")
    assert len(instrumentation.slow) == 1
    assert instrumentation.slow[0] is instrumentation.closed[-1].connection


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        (b"\xff", (ConnectionClose.PROTOCOL_ERROR, "Invalid WebSocket frame")),
        ("12345", (ConnectionClose.MESSAGE_TOO_BIG, "")),
        ("ééé", (ConnectionClose.MESSAGE_TOO_BIG, "")),
        (b"12345", (ConnectionClose.MESSAGE_TOO_BIG, "")),
    ],
)
async def test_invalid_or_oversized_websocket_frames_close_the_connection(
    frame: str | bytes, expected: tuple[ConnectionClose, str]
) -> None:
    app = app_for(demo_service(limits=Limits(max_message_bytes=4)))
    async with WebSocketTestClient(app, "/ws") as client:
        await client.socket.client_send(frame)
        await client.closed()

    assert client.socket.closed == expected


class SessionNotFound(Exception):
    pass


class Login:
    pass


def session_app(**error):
    @gate(raises=[Error(error=SessionNotFound, **error)])
    async def open_session() -> Login:
        raise SessionNotFound("internal lookup detail")

    sessions = Router(
        namespace="sessions", websocket=WebSocket("/ws", requires=open_session)
    )
    feature = Feature(name="sessions", routers=[sessions])
    return Composition(websocket=WebSocket(requires=public), features=[feature]).build(
        FastAPI()
    )


@pytest.mark.parametrize(
    ("status", "close_code"),
    [(401, 1008), (404, 1008), (429, 1013), (503, 1013), (500, 1011)],
)
async def test_gate_failures_refuse_the_handshake_with_declared_errors(
    status: int, close_code: int
) -> None:
    app = session_app(status=status, code="no_session", detail=str)

    refused = await refused_handshake(app, "/ws")

    assert (refused.status_code, refused.close_code) == (status, close_code)
    assert refused.reason == refused.problem.code == "no_session"
    assert refused.problem.detail == "internal lookup detail"


async def test_refused_handshakes_hide_the_exception_message_by_default() -> None:
    refused = await refused_handshake(
        session_app(status=404, code="session_not_found"), "/ws"
    )

    assert refused.problem.title == "Session not found"
    assert refused.problem.detail is None


async def test_cancelling_a_connection_closes_it_as_shutdown() -> None:
    async with asyncio.timeout(10):
        socket = InMemorySocket("/ws")
        task = asyncio.create_task(serve(service, socket))
        await asyncio.sleep(0)
        assert socket.accepted

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert socket.closed == (ConnectionClose.SHUTDOWN, "")


async def test_stream_failures_before_the_first_frame_use_declared_errors() -> None:
    audio = Router(namespace="audio")

    @binary_stream(group_of(audio))
    async def frames() -> AsyncIterator[bytes]:
        raise SessionNotFound("missing")
        yield b""

    mounted_service = ServiceDefinition()
    mounted_service.stream(
        "/audio",
        frames,
        raises=[Error(error=SessionNotFound, status=503, code="session_missing")],
    )

    async with WebSocketTestClient(app_for(mounted_service), "/audio") as client:
        await asyncio.wait_for(client.closed(), 1)

    assert client.socket.closed == (
        ConnectionClose.TRY_AGAIN_LATER,
        "session_missing",
    )


@pytest.mark.parametrize(
    ("raises", "message"),
    [
        pytest.param([SessionNotFound], "Error instance", id="bare-exception"),
        pytest.param(
            [
                Error(error=SessionNotFound, status=404, code="session_not_found"),
                Error(error=SessionNotFound, status=503, code="session_unavailable"),
            ],
            "conflicting exception class",
            id="duplicate-exception",
        ),
    ],
)
def test_raises_takes_one_error_per_exception(raises, message) -> None:
    with pytest.raises(ErrorConfigurationError, match=message):
        WebSocket("/ws", requires=public, raises=raises)


async def test_request_envelope_is_validated_once(monkeypatch) -> None:
    calls = []
    original = RequestEnvelope.model_validate

    def counted(value, *args, **kwargs):
        calls.append(value)
        return original(value, *args, **kwargs)

    monkeypatch.setattr(RequestEnvelope, "model_validate", counted)
    async with WebSocketTestClient(app_for(service), "/ws") as client:
        assert await client.request("demo.echo", {"value": "x"}) == {"value": "x"}

    assert len(calls) == 1
