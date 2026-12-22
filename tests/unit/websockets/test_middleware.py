import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar

import fastapi_canon.websockets.middleware as middleware_module
import fastapi_canon.websockets.runtime as runtime_module
import fastapi_canon.websockets.server as server_module
import pytest
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient
from fastapi_canon.websockets import (
    Middleware,
    RpcConnectionClose,
    RpcConnectionScope,
    RpcRejection,
    RpcRequestScope,
    RpcStreamScope,
    ServeOptions,
    WebSocketNamespace,
)
from fastapi_canon.websockets.adapters import (
    CanonWebSocketRouter,
    serve_websocket,
)
from fastapi_canon.websockets.definition import RpcDefinition
from fastapi_canon.websockets.testing import InMemorySocket, RpcTestClient
from starlette.testclient import WebSocketDenialResponse

from tests.fixtures.lifetimes import cancelling
from tests.fixtures.websockets import router_for

request_id: ContextVar[object] = ContextVar("test.request", default=None)
connection_name: ContextVar[str | None] = ContextVar("test.connection", default=None)


async def test_unregistered_middleware_allocates_no_operation_scopes(monkeypatch):
    def unexpected_scope(*args, **kwargs):
        pytest.fail("Uninstrumented operations must not allocate middleware scopes")

    for module, names in (
        (middleware_module, ("RpcConnectionScope", "RpcConnectionOutcome")),
        (server_module, ("RpcRequestScope", "RpcRequestOutcome", "RpcRequestContext")),
        (runtime_module, ("RpcStreamScope",)),
    ):
        for name in names:
            monkeypatch.setattr(module, name, unexpected_scope)

    channel = WebSocketNamespace("demo")

    @channel.method()
    async def ping() -> str:
        scope = middleware_module.current_serving()
        assert scope is None
        return "pong"

    @channel.stream()
    async def events() -> AsyncIterator[str]:
        yield "event"

    @channel.stream()
    async def frames() -> AsyncIterator[bytes]:
        scope = middleware_module.current_serving()
        assert scope is None
        yield b"frame"

    server = channel.create_server()
    request = {"jsonrpc": "2.0", "id": 1, "method": "demo.ping"}
    assert (await server.handle(request)).result == "pong"
    assert len(await server.handle([request, request])) == 2
    assert await server.handle({"jsonrpc": "2.0", "method": "demo.ping"}) is None
    assert json.loads(await server.handle_json("{"))["error"]["code"] == -32700
    assert (await server.handle([])).error.code == -32600

    rpc = RpcDefinition()
    rpc.socket("/rpc", namespaces=[channel])
    rpc.stream("/stream", frames)
    async with RpcTestClient(rpc, "/rpc") as client:
        assert await client.request("demo.ping") == "pong"
        subscription = await client.request("demo.events.open")
        _, event = await client.next_notification(timeout_seconds=1)
        assert event == {
            "streamId": subscription["streamId"],
            "payload": "event",
        }
    async with RpcTestClient(rpc, "/stream") as client:
        assert await client.next_frame() == b"frame"


async def test_nested_uninstrumented_connection_restores_outer_scope():
    child_channel = WebSocketNamespace("child")

    @child_channel.method()
    async def ping() -> str:
        scope = middleware_module.current_serving()
        assert scope is None
        return "pong"

    child_service = RpcDefinition()
    child_service.socket("/child", namespaces=[child_channel])
    recorder = Recorder()
    channel = WebSocketNamespace("parent")

    @channel.stream()
    async def frames() -> AsyncIterator[bytes]:
        outer = middleware_module.current_serving()
        connection = outer.scope.connection
        async with RpcTestClient(child_service, "/child") as client:
            assert await client.request("child.ping") == "pong"
        scope = middleware_module.current_serving()
        assert scope is outer
        assert outer.scope.connection is connection
        yield b"frame"

    rpc = RpcDefinition(middleware=[recorder])
    rpc.stream("/parent", frames)
    async with RpcTestClient(rpc, "/parent") as client:
        assert await client.next_frame() == b"frame"
        await asyncio.wait_for(client.closed(), 1)
    assert recorder.connections[0].outcome.error is None
    scope = middleware_module.current_serving()
    assert scope is None


async def test_uninstrumented_fastapi_rejection_does_not_update_outer_scope():
    async def authenticate() -> str:
        raise ValueError("Access denied")

    child = RpcDefinition().socket(
        "/child", namespaces=[WebSocketNamespace("child")], context=str
    )
    router = CanonWebSocketRouter(
        context=authenticate, rejections={ValueError: RpcRejection.FORBIDDEN}
    )
    router.mount(child)
    web = FastAPI()
    web.include_router(router)
    messages = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        messages.append(message)

    outer = RpcDefinition(middleware=[Recorder()]).socket(
        "/outer", namespaces=[WebSocketNamespace("outer")]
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
        assert state.rejection is None
    assert messages == [
        {"type": "websocket.close", "code": 1008, "reason": "Access denied"}
    ]


class Recorder(Middleware):
    def __init__(self, name="recorder", order=None):
        self.name = name
        self.order = [] if order is None else order
        self.connections: list[RpcConnectionScope] = []
        self.requests: list[RpcRequestScope] = []
        self.streams: list[RpcStreamScope] = []
        self.frames: list[tuple[str, int]] = []

    @asynccontextmanager
    async def connection(self, scope: RpcConnectionScope) -> AsyncGenerator[None, None]:
        self.connections.append(scope)
        token = connection_name.set(scope.endpoint.name)
        try:
            yield
        finally:
            connection_name.reset(token)

    @asynccontextmanager
    async def request(self, scope: RpcRequestScope) -> AsyncGenerator[None, None]:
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
    async def stream(self, scope: RpcStreamScope) -> AsyncGenerator[None, None]:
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
    channel = WebSocketNamespace("batch")
    entered = 0
    both = asyncio.Event()

    @channel.method()
    async def identify() -> int:
        nonlocal entered
        entered += 1
        if entered == 2:
            both.set()
        await both.wait()
        return request_id.get()

    server = channel.create_server(middleware=[outer, inner])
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


async def test_service_endpoint_and_serving_middleware_compose_once():
    async with asyncio.timeout(10):
        order = []
        adapter, service, endpoint = [
            Recorder(name, order) for name in ("adapter", "service", "endpoint")
        ]
        channel = WebSocketNamespace("demo")

        @channel.method()
        async def ping() -> str:
            assert connection_name.get() == "rpc"
            return "pong"

        rpc = RpcDefinition(middleware=[service])
        mounted = rpc.socket("/rpc", namespaces=[channel], middleware=[endpoint])
        socket = InMemorySocket("/rpc")
        task = asyncio.create_task(
            mounted.serve(socket, ServeOptions(middleware=[adapter]))
        )
        await socket.client_send('{"jsonrpc":"2.0","id":1,"method":"demo.ping"}')
        assert "pong" in await socket.client_receive()
        await socket.client_disconnect()
        await task
        assert order == [
            "enter:adapter",
            "enter:service",
            "enter:endpoint",
            "exit:endpoint",
            "exit:service",
            "exit:adapter",
        ]
        assert all(len(item.connections) == 1 for item in (adapter, service, endpoint))


async def test_notifications_invalid_json_and_invalid_batches_have_outcomes():
    recorder = Recorder()
    channel = WebSocketNamespace("demo")

    @channel.method()
    async def broken() -> None:
        raise ValueError("private failure")

    server = channel.create_server(middleware=[recorder])
    assert await server.handle({"jsonrpc": "2.0", "method": "demo.broken"}) is None
    await server.handle_json("{")
    await server.handle([])
    assert len(recorder.requests) == 3
    assert recorder.requests[0].request.notification
    assert isinstance(recorder.requests[0].outcome.error, ValueError)
    assert recorder.requests[0].outcome.error_code == "-32603"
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

        channel = WebSocketNamespace("demo")

        @channel.method()
        async def wait() -> None:
            started.set()
            await asyncio.Event().wait()

        server = channel.create_server(
            middleware=[Instrumentation(), *([recorder] if with_middleware else [])]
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
        channel = WebSocketNamespace("media")

        @channel.stream()
        async def frames() -> AsyncIterator[bytes]:
            try:
                assert connection_name.get() == "media"
                yield b"one"
                await asyncio.Event().wait()
            finally:
                released.append(True)

        rpc = RpcDefinition(middleware=[recorder])
        endpoint = rpc.stream("/media", frames)
        socket = InMemorySocket("/media")
        task = asyncio.create_task(endpoint.serve(socket))
        assert await socket.client_receive() == b"one"
        await end(socket, task)
        assert released == [True]
        assert recorder.frames == [("sent", 3)]
        assert recorder.streams[0].outcome.cancelled is cancelled
        assert recorder.connections[0].outcome.cancelled is cancelled


async def test_handshake_rejection_is_observed():
    recorder = Recorder()
    channel = WebSocketNamespace("media")

    @channel.stream()
    async def frames() -> AsyncIterator[bytes]:
        yield b"unused"

    rpc = RpcDefinition(middleware=[recorder])
    endpoint = rpc.stream("/media", frames, subprotocol="required")
    await endpoint.serve(InMemorySocket("/media"))
    assert not recorder.connections[0].outcome.accepted
    assert recorder.connections[0].outcome.rejection is RpcRejection.PROTOCOL_ERROR
    assert not recorder.streams


async def test_middleware_failures_cannot_replace_a_response(caplog):
    class Broken(Middleware):
        @asynccontextmanager
        async def request(self, scope: RpcRequestScope) -> AsyncGenerator[None, None]:
            if scope.request.request_id == 1:
                raise RuntimeError("enter failed")
            yield
            raise RuntimeError("exit failed")

    channel = WebSocketNamespace("demo")

    @channel.method()
    async def ping() -> str:
        return "pong"

    server = channel.create_server(middleware=[Broken()])
    for i in (1, 2):
        assert (
            await server.handle({"jsonrpc": "2.0", "id": i, "method": "demo.ping"})
        ).result == "pong"
    assert "enter failed" in caplog.text and "exit failed" in caplog.text


def test_fastapi_observes_context_rejections_and_does_not_enter_twice():
    recorder = Recorder()
    channel = WebSocketNamespace("demo")

    @channel.method()
    async def ping() -> str:
        return "pong"

    rpc = RpcDefinition()
    endpoint = rpc.socket("/rpc", namespaces=[channel], context=str)

    async def authenticate() -> str:
        assert connection_name.get() == "rpc"
        raise ValueError("Access denied")

    router = CanonWebSocketRouter(
        context=authenticate,
        middleware=[recorder],
        rejections={ValueError: RpcRejection.FORBIDDEN},
    )
    router.mount(endpoint)
    web = FastAPI()
    web.include_router(router)
    with (
        TestClient(web) as client,
        pytest.raises(WebSocketDenialResponse),
        client.websocket_connect("/rpc"),
    ):
        pass
    assert len(recorder.connections) == 1
    outcome = recorder.connections[0].outcome
    assert not outcome.accepted
    assert outcome.rejection is RpcRejection.FORBIDDEN
    assert isinstance(outcome.error, ValueError)

    second = Recorder()
    other = RpcDefinition(middleware=[second])
    other.socket("/rpc", namespaces=[channel])
    app = FastAPI()
    app.include_router(router_for(other))
    with TestClient(app) as client, client.websocket_connect("/rpc") as socket:
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "demo.ping"})
        assert socket.receive_json()["result"] == "pong"
    assert len(second.connections) == 1 and len(second.requests) == 1


async def test_structural_middleware_needs_no_observer_methods():
    class Structural:
        def connection(self, scope):
            return nullcontext()

        def request(self, scope):
            return nullcontext()

        def stream(self, scope):
            return nullcontext()

    channel = WebSocketNamespace("demo")

    @channel.method()
    async def ping() -> str:
        return "pong"

    rpc = RpcDefinition(middleware=[Structural()])
    rpc.socket("/rpc", namespaces=[channel])
    async with RpcTestClient(rpc, "/rpc") as client:
        assert await client.request("demo.ping") == "pong"


async def test_partial_middleware_entry_cancellation_unwinds_entered_scopes():
    recorder = Recorder()

    class Cancel(Middleware):
        @asynccontextmanager
        async def request(self, scope: RpcRequestScope) -> AsyncGenerator[None, None]:
            raise asyncio.CancelledError()
            yield

    channel = WebSocketNamespace("demo")

    @channel.method()
    async def ping() -> str:
        raise AssertionError("handler must not run")

    server = channel.create_server(middleware=[recorder, Cancel()])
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

        channel = WebSocketNamespace("media")

        @channel.stream()
        async def frames() -> AsyncIterator[bytes]:
            try:
                yield b"one"
                await asyncio.Event().wait()
            finally:
                cleanup.append("generator")

        rpc = RpcDefinition(middleware=[recorder])
        endpoint = rpc.stream("/media", frames)
        socket = InMemorySocket("/media")
        task = asyncio.create_task(
            endpoint.serve(socket, ServeOptions(resolver=Resolver()))
        )
        assert await socket.client_receive() == b"one"
        await socket.client_disconnect()
        await task
        assert cleanup == ["generator", "di"]
        assert isinstance(recorder.streams[0].outcome.error, ValueError)
        assert isinstance(recorder.connections[0].outcome.error, ValueError)


def custom_handler_app(middleware, handler):
    endpoint = RpcDefinition(middleware=middleware).socket(
        "/rpc", namespaces=[WebSocketNamespace("demo")]
    )
    router = CanonWebSocketRouter()
    router.mount(endpoint, handler=handler)
    web = FastAPI()
    web.include_router(router)
    return web


def test_custom_handlers_report_their_close_codes():
    recorder = Recorder()

    async def handler(websocket: WebSocket) -> None:
        await websocket.accept()
        assert recorder.connections[0].connection is not None
        await websocket.close(4001, "custom close")

    web = custom_handler_app([recorder], handler)
    with TestClient(web) as client, client.websocket_connect("/rpc") as socket:
        assert socket.receive()["code"] == 4001
    assert len(recorder.connections) == 1
    scope = recorder.connections[0]
    assert scope.connection.closed
    assert scope.outcome.accepted
    assert scope.outcome.error is None
    assert scope.outcome.accepted_duration_seconds > 0
    assert scope.outcome.close_code is RpcConnectionClose.OTHER
    assert scope.outcome.raw_close_code == 4001


def test_custom_handlers_report_peer_disconnects():
    recorder = Recorder()

    async def handler(websocket: WebSocket) -> None:
        await websocket.accept()
        assert recorder.connections[0].connection is not None
        await websocket.send_text("ready")
        with pytest.raises(WebSocketDisconnect):
            await websocket.receive_text()

    web = custom_handler_app([recorder], handler)
    with TestClient(web) as client, client.websocket_connect("/rpc") as socket:
        assert socket.receive_text() == "ready"
        socket.close(1001, "peer shutdown")
    assert len(recorder.connections) == 1
    scope = recorder.connections[0]
    assert scope.connection.closed
    assert scope.outcome.accepted
    assert scope.outcome.error is None
    assert scope.outcome.accepted_duration_seconds > 0
    assert scope.outcome.close_code is RpcConnectionClose.SHUTDOWN
    assert scope.outcome.raw_close_code == 1001


def test_custom_handlers_support_activity_callbacks_on_middleware():
    opened, closed = [], []

    class Instrumentation(Middleware):
        async def connection_opened(self, connection):
            opened.append(connection)

        @asynccontextmanager
        async def connection(self, scope):
            try:
                yield
            finally:
                closed.append(scope)

    async def handler(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.close(4001, "custom close")

    web = custom_handler_app([Instrumentation()], handler)
    with TestClient(web) as client, client.websocket_connect("/rpc") as socket:
        assert socket.receive()["code"] == 4001
    assert len(opened) == len(closed) == 1
    assert closed[0].connection is opened[0]
    assert closed[0].outcome.close_code is RpcConnectionClose.OTHER
    assert closed[0].outcome.raw_close_code == 4001
    assert closed[0].outcome.duration_seconds >= 0


def test_custom_handlers_without_middleware_keep_the_plain_websocket():
    observed = []

    async def handler(websocket: WebSocket) -> None:
        observed.append(
            (
                middleware_module.current_serving(),
                websocket.send.__func__,
                websocket.receive.__func__,
            )
        )
        await websocket.accept()
        await websocket.close(4001, "custom close")

    web = custom_handler_app([], handler)
    with TestClient(web) as client, client.websocket_connect("/rpc") as socket:
        assert socket.receive()["code"] == 4001
    assert observed == [(None, WebSocket.send, WebSocket.receive)]


def delegating_app(endpoint, delegated):
    async def handler(websocket: WebSocket) -> None:
        await serve_websocket(endpoint, websocket, ServeOptions(middleware=[delegated]))

    router = CanonWebSocketRouter()
    router.mount(endpoint, handler=handler)
    web = FastAPI()
    web.include_router(router)
    return web


def recorders_for(registered, delegated, order):
    recorders = {name: Recorder(name, order) for name in {*registered, delegated}}
    return [recorders[name] for name in registered], recorders[delegated], recorders


@pytest.mark.parametrize(
    ("registered", "delegated_name", "expected_order"),
    [
        pytest.param(
            ["configured"],
            "configured",
            ["enter:configured", "exit:configured"],
            id="registered-shared",
        ),
        pytest.param(
            ["configured"],
            "delegated",
            [
                "enter:configured",
                "enter:delegated",
                "exit:delegated",
                "exit:configured",
            ],
            id="registered-separate",
        ),
        pytest.param(
            [],
            "delegated",
            ["enter:delegated", "exit:delegated"],
            id="unregistered",
        ),
    ],
)
def test_custom_socket_handlers_compose_delegated_middleware_once(
    registered, delegated_name, expected_order
):
    order = []
    configured, delegated, recorders = recorders_for(registered, delegated_name, order)
    channel = WebSocketNamespace("demo")

    @channel.method()
    async def ping() -> str:
        return "pong"

    endpoint = RpcDefinition(middleware=configured).socket("/rpc", namespaces=[channel])
    web = delegating_app(endpoint, delegated)
    with TestClient(web) as client, client.websocket_connect("/rpc") as socket:
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "demo.ping"})
        assert socket.receive_json()["result"] == "pong"
    for recorder in recorders.values():
        assert len(recorder.connections) == 1
        assert recorder.connections[0].outcome.accepted
        assert len(recorder.requests) == 1
    assert order == expected_order


@pytest.mark.parametrize(
    ("registered", "delegated_name"),
    [
        pytest.param(["configured"], "configured", id="registered-shared"),
        pytest.param(["configured"], "delegated", id="registered-separate"),
        pytest.param([], "delegated", id="unregistered"),
    ],
)
def test_custom_stream_handlers_compose_delegated_middleware_once(
    registered, delegated_name
):
    configured, delegated, recorders = recorders_for(registered, delegated_name, [])
    channel = WebSocketNamespace("demo")

    @channel.stream()
    async def frames() -> AsyncIterator[bytes]:
        yield b"frame"

    endpoint = RpcDefinition(middleware=configured).stream("/rpc", frames)
    web = delegating_app(endpoint, delegated)
    with TestClient(web) as client, client.websocket_connect("/rpc") as socket:
        assert socket.receive_bytes() == b"frame"
        assert socket.receive()["code"] == 1000
    for recorder in recorders.values():
        assert len(recorder.connections) == 1
        assert recorder.connections[0].outcome.accepted
        assert len(recorder.streams) == 1


def accepting_handler(accepted):
    async def handler(websocket: WebSocket) -> None:
        await websocket.accept()
        accepted.set()
        await asyncio.Event().wait()

    return handler


def serve_asgi(web, send):
    async def receive():
        return {"type": "websocket.connect"}

    scope = {"type": "websocket", "path": "/rpc", "query_string": b"", "headers": []}
    return asyncio.create_task(web(scope, receive, send))


async def discard(message):
    return None


async def test_custom_handlers_report_cancellation():
    async with asyncio.timeout(10):
        recorder = Recorder()
        accepted = asyncio.Event()
        web = custom_handler_app([recorder], accepting_handler(accepted))
        task = serve_asgi(web, discard)
        async with cancelling(task):
            await asyncio.wait_for(accepted.wait(), timeout=5)
        with pytest.raises(asyncio.CancelledError):
            await task
        outcome = recorder.connections[0].outcome
        assert outcome.accepted
        assert outcome.cancelled
        assert outcome.close_code is RpcConnectionClose.SHUTDOWN
        assert recorder.connections[0].connection.closed


async def test_custom_handlers_report_failed_acceptance():
    async with asyncio.timeout(10):
        recorder = Recorder()
        failure = RuntimeError("accept failed")

        async def send(message):
            if message["type"] == "websocket.accept":
                raise failure

        web = custom_handler_app([recorder], accepting_handler(asyncio.Event()))
        with pytest.raises(RuntimeError, match="accept failed"):
            await serve_asgi(web, send)
        outcome = recorder.connections[0].outcome
        assert not outcome.accepted
        assert not outcome.cancelled
        assert outcome.error is failure
        assert outcome.accepted_duration_seconds is None
