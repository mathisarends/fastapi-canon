import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

import fastapi_canon.websockets.middleware as middleware_module
import fastapi_canon.websockets.runtime as runtime_module
import fastapi_canon.websockets.server as server_module
from fastapi_canon import Composition, Error, Feature, Router, WebSocket, gate, public
from fastapi_canon.websockets import (
    ConnectionClose,
    ConnectionScope,
    Middleware,
    RequestScope,
    StreamScope,
)
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.groups import binary_stream
from fastapi_canon.websockets.options import ServeOptions
from tests.fixtures.lifetimes import cancelling
from tests.fixtures.websocket_calls import group_of, server_for
from tests.fixtures.websockets import app_for
from tests.unit.websockets.tasks import serve
from tests.unit.websockets.testing import (
    InMemorySocket,
    WebSocketTestClient,
    refused_handshake,
)

request_id: ContextVar[object] = ContextVar("test.request", default=None)
connection_name: ContextVar[str | None] = ContextVar("test.connection", default=None)


async def test_unregistered_middleware_allocates_no_operation_scopes(monkeypatch):
    def unexpected_scope(*args, **kwargs):
        pytest.fail("Uninstrumented operations must not allocate middleware scopes")

    for module, names in (
        (middleware_module, ("ConnectionScope", "ConnectionOutcome")),
        (server_module, ("RequestScope", "RequestOutcome", "RequestContext")),
        (runtime_module, ("StreamScope",)),
    ):
        for name in names:
            monkeypatch.setattr(module, name, unexpected_scope)

    router = Router(requires=public, namespace="demo")

    @router.ws.method()
    async def ping() -> str:
        scope = middleware_module.current_serving()
        assert scope is None
        return "pong"

    @router.ws.stream()
    async def events() -> AsyncIterator[str]:
        yield "event"

    @binary_stream(group_of(router))
    async def frames() -> AsyncIterator[bytes]:
        scope = middleware_module.current_serving()
        assert scope is None
        yield b"frame"

    server = server_for(router)
    request = {"jsonrpc": "2.0", "id": 1, "method": "demo.ping"}
    assert (await server.handle(request)).result == "pong"
    assert len(await server.handle([request, request])) == 2
    assert await server.handle({"jsonrpc": "2.0", "method": "demo.ping"}) is None
    assert json.loads(await server.handle_json("{"))["error"]["code"] == -32700
    assert (await server.handle([])).error.code == -32600

    mounted_service = ServiceDefinition()
    mounted_service.socket("/ws", groups=[group_of(router)])
    mounted_service.stream("/stream", frames)
    async with WebSocketTestClient(app_for(mounted_service), "/ws") as client:
        assert await client.request("demo.ping") == "pong"
        subscription = await client.request("demo.events.open")
        _, event = await client.next_notification(timeout_seconds=1)
        assert event == {
            "streamId": subscription["streamId"],
            "payload": "event",
        }
    async with WebSocketTestClient(app_for(mounted_service), "/stream") as client:
        assert await client.next_frame() == b"frame"


async def test_nested_uninstrumented_connection_restores_outer_scope():
    child_router = Router(requires=public, namespace="child")

    @child_router.ws.method()
    async def ping() -> str:
        scope = middleware_module.current_serving()
        assert scope is None
        return "pong"

    child_service = ServiceDefinition()
    child_service.socket("/child", groups=[group_of(child_router)])
    recorder = Recorder()
    router = Router(namespace="parent")

    @binary_stream(group_of(router))
    async def frames() -> AsyncIterator[bytes]:
        outer = middleware_module.current_serving()
        connection = outer.scope.connection
        async with WebSocketTestClient(app_for(child_service), "/child") as client:
            assert await client.request("child.ping") == "pong"
        scope = middleware_module.current_serving()
        assert scope is outer
        assert outer.scope.connection is connection
        yield b"frame"

    mounted_service = ServiceDefinition(middleware=[recorder])
    mounted_service.stream("/parent", frames)
    async with WebSocketTestClient(app_for(mounted_service), "/parent") as client:
        assert await client.next_frame() == b"frame"
        await asyncio.wait_for(client.closed(), 1)
    assert recorder.connections[0].outcome.error is None
    scope = middleware_module.current_serving()
    assert scope is None


ACCESS_DENIED = Error(error=ValueError, status=403, code="access_denied")


def refusing_app(path, requires, *, middleware=()):
    socket = WebSocket(path, name="websocket", requires=requires, middleware=middleware)
    demo = Router(namespace="demo", websocket=socket)
    feature = Feature(name="demo", routers=[demo])
    return Composition(features=[feature]).build(FastAPI())


async def test_uninstrumented_refusal_does_not_update_the_outer_scope():
    @gate(raises=[ACCESS_DENIED])
    async def allowed() -> bool:
        raise ValueError("Access denied")

    web = refusing_app("/child", allowed)
    messages = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        messages.append(message)

    outer = ServiceDefinition(middleware=[Recorder()]).socket(
        "/outer", groups=[group_of(Router(namespace="outer"))]
    )
    async with middleware_module.serving_scope(
        outer, InMemorySocket("/outer")
    ) as state:
        await web(
            {"type": "websocket", "path": "/child", "query_string": b"", "headers": []},
            receive,
            send,
        )
        assert state.error is None
        assert state.denial is None
    assert messages == [
        {"type": "websocket.close", "code": 1008, "reason": "access_denied"}
    ]


class Recorder(Middleware):
    def __init__(self, name="recorder", order=None):
        self.name = name
        self.order = [] if order is None else order
        self.connections: list[ConnectionScope] = []
        self.requests: list[RequestScope] = []
        self.streams: list[StreamScope] = []
        self.frames: list[tuple[str, int]] = []

    @asynccontextmanager
    async def connection(self, scope: ConnectionScope) -> AsyncGenerator[None, None]:
        self.connections.append(scope)
        token = connection_name.set(scope.endpoint.name)
        try:
            yield
        finally:
            connection_name.reset(token)

    @asynccontextmanager
    async def request(self, scope: RequestScope) -> AsyncGenerator[None, None]:
        self.requests.append(scope)
        self.order.append(f"enter:{self.name}")
        token = request_id.set(scope.request.request_id)
        try:
            yield
        finally:
            self.order.append(f"exit:{self.name}")
            assert scope.outcome is not None
            assert request_id.get() == scope.request.request_id
            request_id.reset(token)

    @asynccontextmanager
    async def stream(self, scope: StreamScope) -> AsyncGenerator[None, None]:
        self.streams.append(scope)
        yield

    async def stream_frame_sent(self, connection, size):
        self.frames.append(("sent", size))

    async def stream_frame_received(self, connection, size):
        self.frames.append(("received", size))


async def test_batch_scopes_are_isolated_and_ordered():
    order = []
    outer = Recorder("outer", order)
    inner = Recorder("inner", order)
    router = Router(requires=public, namespace="batch")
    entered = 0
    both = asyncio.Event()

    @router.ws.method()
    async def identify() -> int:
        nonlocal entered
        entered += 1
        if entered == 2:
            both.set()
        await both.wait()
        return request_id.get()

    server = server_for(router, middleware=[outer, inner])
    result = await server.handle(
        [{"jsonrpc": "2.0", "id": i, "method": "batch.identify"} for i in (7, 8)]
    )
    assert [item.result for item in result] == [7, 8]
    assert request_id.get() is None
    assert len(outer.requests) == len(inner.requests) == 2
    assert order == [
        "enter:outer",
        "enter:inner",
        "enter:outer",
        "enter:inner",
        "exit:inner",
        "exit:outer",
        "exit:inner",
        "exit:outer",
    ]


async def test_service_and_endpoint_middleware_compose_once():
    async with asyncio.timeout(10):
        order = []
        service, endpoint = [Recorder(name, order) for name in ("service", "endpoint")]
        router = Router(requires=public, namespace="demo")

        @router.ws.method()
        async def ping() -> str:
            assert connection_name.get() == "ws"
            return "pong"

        mounted_service = ServiceDefinition(middleware=[service])
        mounted_service.socket("/ws", groups=[group_of(router)], middleware=[endpoint])
        socket = InMemorySocket("/ws")
        task = asyncio.create_task(serve(mounted_service, socket))
        await socket.client_send('{"jsonrpc":"2.0","id":1,"method":"demo.ping"}')
        assert "pong" in await socket.client_receive()
        await socket.client_disconnect()
        await task
        assert order == [
            "enter:service",
            "enter:endpoint",
            "exit:endpoint",
            "exit:service",
        ]
        assert all(len(item.connections) == 1 for item in (service, endpoint))


async def test_notifications_invalid_json_and_invalid_batches_have_outcomes():
    recorder = Recorder()
    router = Router(requires=public, namespace="demo")

    @router.ws.method()
    async def broken() -> None:
        raise ValueError("private failure")

    server = server_for(router, middleware=[recorder])
    assert await server.handle({"jsonrpc": "2.0", "method": "demo.broken"}) is None
    await server.handle_json("{")
    await server.handle([])
    assert len(recorder.requests) == 3
    assert recorder.requests[0].request.notification
    assert isinstance(recorder.requests[0].outcome.error, ValueError)
    assert recorder.requests[0].outcome.code == "internal_error"
    assert all(scope.outcome.error is not None for scope in recorder.requests)


@pytest.mark.parametrize(
    ("with_middleware", "cancelled_requests"),
    [
        pytest.param(False, [], id="without-middleware"),
        pytest.param(True, [True], id="with-middleware"),
    ],
)
async def test_request_cancellation_finishes_all_middleware(
    with_middleware, cancelled_requests
):
    async with asyncio.timeout(10):
        started = asyncio.Event()
        recorder = Recorder()
        finished = []

        class Instrumentation(Middleware):
            @asynccontextmanager
            async def request(self, scope):
                try:
                    yield
                finally:
                    finished.append(scope.outcome)

        router = Router(requires=public, namespace="demo")

        @router.ws.method()
        async def wait() -> None:
            started.set()
            await asyncio.Event().wait()

        server = server_for(
            router,
            middleware=[Instrumentation(), *([recorder] if with_middleware else [])],
        )
        task = asyncio.create_task(
            server.handle({"jsonrpc": "2.0", "id": 1, "method": "demo.wait"})
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(finished) == 1
        assert isinstance(finished[0].error, asyncio.CancelledError)
        assert [
            scope.outcome.cancelled for scope in recorder.requests
        ] == cancelled_requests


async def disconnect_peer(socket, task):
    await socket.client_disconnect()
    await task


async def cancel_serving(socket, task):
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.parametrize(
    ("end", "cancelled"),
    [
        pytest.param(disconnect_peer, False, id="disconnect"),
        pytest.param(cancel_serving, True, id="cancel"),
    ],
)
async def test_stream_cleanup_and_cancellation(end, cancelled):
    async with asyncio.timeout(10):
        recorder = Recorder()
        released = []
        router = Router(namespace="media")

        @binary_stream(group_of(router))
        async def frames() -> AsyncIterator[bytes]:
            try:
                assert connection_name.get() == "media"
                yield b"one"
                await asyncio.Event().wait()
            finally:
                released.append(True)

        mounted_service = ServiceDefinition(middleware=[recorder])
        mounted_service.stream("/media", frames)
        socket = InMemorySocket("/media")
        task = asyncio.create_task(serve(mounted_service, socket))
        assert await socket.client_receive() == b"one"
        await end(socket, task)
        assert released == [True]
        assert recorder.frames == [("sent", 3)]
        assert recorder.streams[0].outcome.cancelled is cancelled
        assert recorder.connections[0].outcome.cancelled is cancelled


async def test_handshake_rejection_is_observed():
    recorder = Recorder()
    router = Router(namespace="media")

    @binary_stream(group_of(router))
    async def frames() -> AsyncIterator[bytes]:
        yield b"unused"

    mounted_service = ServiceDefinition(middleware=[recorder])
    mounted_service.stream("/media", frames, subprotocol="required")
    await refused_handshake(app_for(mounted_service), "/media")
    (connection,) = recorder.connections
    assert not connection.outcome.accepted
    assert connection.outcome.status == 400
    assert connection.outcome.code == "http_400"
    assert not recorder.streams


async def test_middleware_failures_cannot_replace_a_response(caplog):
    class Broken(Middleware):
        @asynccontextmanager
        async def request(self, scope: RequestScope) -> AsyncGenerator[None, None]:
            if scope.request.request_id == 1:
                raise RuntimeError("enter failed")
            yield
            raise RuntimeError("exit failed")

    router = Router(requires=public, namespace="demo")

    @router.ws.method()
    async def ping() -> str:
        return "pong"

    server = server_for(router, middleware=[Broken()])
    for i in (1, 2):
        assert (
            await server.handle({"jsonrpc": "2.0", "id": i, "method": "demo.ping"})
        ).result == "pong"
    assert "enter failed" in caplog.text and "exit failed" in caplog.text


def test_context_refusals_are_observed_once():
    recorder = Recorder()

    @gate(raises=[ACCESS_DENIED])
    async def allowed() -> bool:
        assert connection_name.get() == "websocket"
        raise ValueError("Access denied")

    web = refusing_app("/ws", allowed, middleware=[recorder])
    with (
        TestClient(web) as client,
        pytest.raises(WebSocketDenialResponse),
        client.websocket_connect("/ws"),
    ):
        pass
    assert len(recorder.connections) == 1
    outcome = recorder.connections[0].outcome
    assert not outcome.accepted
    assert outcome.status == 403
    assert outcome.code == "access_denied"
    assert isinstance(outcome.error, ValueError)


def ping_app(recorder):
    router = Router(requires=public, namespace="demo")

    @router.ws.method()
    async def ping() -> str:
        return "pong"

    mounted_service = ServiceDefinition(middleware=[recorder])
    mounted_service.socket("/ws", groups=[group_of(router)])
    return app_for(mounted_service)


@pytest.mark.parametrize(
    ("code", "close"),
    [(1001, ConnectionClose.SHUTDOWN), (4001, ConnectionClose.OTHER)],
)
async def test_connection_outcomes_report_the_peer_close_code(code, close):
    recorder = Recorder()
    async with WebSocketTestClient(ping_app(recorder), "/ws") as client:
        assert await client.request("demo.ping") == "pong"
        await client.socket.client_disconnect(code, "peer closed")
    assert len(recorder.connections) == len(recorder.requests) == 1
    scope = recorder.connections[0]
    assert scope.connection.closed
    assert scope.outcome.accepted
    assert scope.outcome.error is None
    assert scope.outcome.accepted_duration_seconds > 0
    assert scope.outcome.close_code is close
    assert scope.outcome.raw_close_code == code


async def test_structural_middleware_needs_no_observer_methods():
    class Structural:
        def connection(self, scope):
            return nullcontext()

        def request(self, scope):
            return nullcontext()

        def stream(self, scope):
            return nullcontext()

    router = Router(requires=public, namespace="demo")

    @router.ws.method()
    async def ping() -> str:
        return "pong"

    mounted_service = ServiceDefinition(middleware=[Structural()])
    mounted_service.socket("/ws", groups=[group_of(router)])
    async with WebSocketTestClient(app_for(mounted_service), "/ws") as client:
        assert await client.request("demo.ping") == "pong"


async def test_partial_middleware_entry_cancellation_unwinds_entered_scopes():
    recorder = Recorder()

    class Cancel(Middleware):
        @asynccontextmanager
        async def request(self, scope: RequestScope) -> AsyncGenerator[None, None]:
            raise asyncio.CancelledError
            yield

    router = Router(requires=public, namespace="demo")

    @router.ws.method()
    async def ping() -> str:
        raise AssertionError("handler must not run")

    server = server_for(router, middleware=[recorder, Cancel()])
    with pytest.raises(asyncio.CancelledError):
        await server.handle({"jsonrpc": "2.0", "id": 1, "method": "demo.ping"})
    assert recorder.requests[0].outcome.cancelled
    assert recorder.order == ["enter:recorder", "exit:recorder"]


async def test_stream_generator_and_di_cleanup_errors_are_observed():
    async with asyncio.timeout(10):
        recorder = Recorder()
        cleanup = []

        class Resolver:
            async def resolve(self, dependency):
                raise LookupError(dependency)

            @asynccontextmanager
            async def enter_scope(self) -> AsyncGenerator["Resolver", None]:
                try:
                    yield self
                finally:
                    cleanup.append("di")
                    raise ValueError("DI cleanup failed")

        router = Router(namespace="media")

        @binary_stream(group_of(router))
        async def frames() -> AsyncIterator[bytes]:
            try:
                yield b"one"
                await asyncio.Event().wait()
            finally:
                cleanup.append("generator")

        mounted_service = ServiceDefinition(middleware=[recorder])
        mounted_service.stream("/media", frames)
        socket = InMemorySocket("/media")
        options = ServeOptions(resolver=Resolver())
        task = asyncio.create_task(serve(mounted_service, socket, options))
        assert await socket.client_receive() == b"one"
        await socket.client_disconnect()
        await task
        assert cleanup == ["generator", "di"]
        assert isinstance(recorder.streams[0].outcome.error, ValueError)
        assert isinstance(recorder.connections[0].outcome.error, ValueError)


def serve_asgi(web, send):
    messages = asyncio.Queue()
    messages.put_nowait({"type": "websocket.connect"})
    scope = {"type": "websocket", "path": "/ws", "query_string": b"", "headers": []}
    return asyncio.create_task(web(scope, messages.get, send))


async def test_connection_outcomes_report_cancellation():
    async with asyncio.timeout(10):
        recorder = Recorder()
        accepted = asyncio.Event()

        async def send(message):
            if message["type"] == "websocket.accept":
                accepted.set()

        task = serve_asgi(ping_app(recorder), send)
        async with cancelling(task):
            await asyncio.wait_for(accepted.wait(), timeout=5)
        with pytest.raises(asyncio.CancelledError):
            await task
        outcome = recorder.connections[0].outcome
        assert outcome.accepted
        assert outcome.cancelled
        assert outcome.close_code is ConnectionClose.SHUTDOWN
        assert recorder.connections[0].connection.closed


async def test_connection_outcomes_report_failed_acceptance():
    async with asyncio.timeout(10):
        recorder = Recorder()
        failure = RuntimeError("accept failed")

        async def send(message):
            if message["type"] == "websocket.accept":
                raise failure

        with pytest.raises(RuntimeError, match="accept failed"):
            await serve_asgi(ping_app(recorder), send)
        outcome = recorder.connections[0].outcome
        assert not outcome.accepted
        assert not outcome.cancelled
        assert outcome.error is failure
        assert outcome.accepted_duration_seconds is None
