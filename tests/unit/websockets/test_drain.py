import asyncio
import json
import socket as sockets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from fastapi_canon import Error, Inject, Router, authenticated
from fastapi_canon.websockets import ConnectionClose, Drain, Middleware, Socket
from fastapi_canon.websockets.connection import Disconnect
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.groups import binary_stream
from fastapi_canon.websockets.options import ServeOptions
from fastapi_canon.websockets.testing import (
    HandshakeRejected,
    InMemorySocket,
    InMemorySocketFactory,
)
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from tests.fixtures.lifetimes import cancelling, uvicorn_running
from tests.fixtures.websocket_calls import group_of, socket_of
from tests.fixtures.websockets import app_for, app_with, drain_of, router_for
from tests.unit.websockets.tasks import disconnected, released, serve


def request(request_id, method="work.slow"):
    return json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method})


def slow_service(*, middleware=()):
    entered, release, cancelled = (asyncio.Event() for _ in range(3))
    router = Router(namespace="work")

    @router.ws.method()
    async def slow() -> int:
        entered.set()
        try:
            await release.wait()
            return 42
        finally:
            cancelled.set()

    service = ServiceDefinition(middleware=middleware)
    service.socket("/ws", groups=[group_of(router)])
    return service, entered, release, cancelled


async def test_drain_delivers_response_rejects_new_work_and_reports_restart():
    async with asyncio.timeout(10):
        before = asyncio.all_tasks()
        observed, scopes = [], []

        class Instrumentation(Middleware):
            @asynccontextmanager
            async def connection(self, scope):
                yield
                if scope.connection is not None:
                    observed.append(scope.connection)

        class ScopeRecorder(Middleware):
            @asynccontextmanager
            async def connection(self, scope):
                yield
                scopes.append(scope)

        service, entered, release, _ = slow_service(
            middleware=[Instrumentation(), ScopeRecorder()]
        )
        app = app_for(service)
        drain = await drain_of(app)
        async with InMemorySocketFactory(app) as factory:
            client = await factory("ws://test/ws")
            await client.send(request(1))
            await entered.wait()
            draining = asyncio.create_task(drain.drain(timeout_seconds=2))
            await asyncio.sleep(0)
            assert drain.draining
            await client.send(request(2))
            response = json.loads(await client.recv())
            assert response["id"] == 2
            assert response["error"]["data"]["code"] == "server_shutting_down"
            with pytest.raises(HandshakeRejected) as denied:
                await factory("ws://test/ws")
            assert denied.value.status_code == 503
            assert denied.value.close_code == 1013
            release.set()
            assert json.loads(await client.recv()) == {
                "jsonrpc": "2.0",
                "id": 1,
                "result": 42,
            }
            await draining
            with pytest.raises(Disconnect):
                await client.recv()
            assert client.close_code == 1012
            assert drain.connection_count == 0
            await drain.drain(timeout_seconds=0)
        assert observed[0].close_code == ConnectionClose.SERVICE_RESTART
        accepted = next(scope for scope in scopes if scope.connection is not None)
        assert accepted.connection.close_code == ConnectionClose.SERVICE_RESTART
        assert not asyncio.all_tasks() - before


async def test_controlled_grace_expiry_cancels_stuck_work_and_cleans_sessions(
    monkeypatch,
):
    async with asyncio.timeout(10):
        import fastapi_canon.websockets.drain as module

        before = asyncio.all_tasks()
        expired, timer_started = asyncio.Event(), asyncio.Event()
        proxy = SimpleNamespace(**vars(asyncio))
        real_wait = asyncio.wait
        calls = []

        async def wait(work, *, timeout):
            calls.append(timeout)
            if len(calls) == 1:
                timer_started.set()
                await expired.wait()
                return set(), set(work)
            return await real_wait(work, timeout=timeout)

        proxy.wait = wait
        monkeypatch.setattr(module, "asyncio", proxy)
        service, entered, _, cancelled = slow_service()
        app = app_for(service)
        drain = await drain_of(app)
        async with InMemorySocketFactory(app) as factory:
            client = await factory("ws://test/ws")
            await client.send(request(1))
            await entered.wait()
            first = asyncio.create_task(drain.drain(timeout_seconds=10))
            await timer_started.wait()
            second = asyncio.create_task(drain.drain(timeout_seconds=1))
            first.cancel("caller stopped waiting")
            with pytest.raises(asyncio.CancelledError, match="caller stopped"):
                await first
            expired.set()
            await second
            assert cancelled.is_set()
            assert client.close_code == 1012
            assert calls[0] == 9
            assert calls[1] <= 10
            assert drain.connection_count == 0
        assert not asyncio.all_tasks() - before


async def test_drain_flushes_queued_response_before_closing():
    async with asyncio.timeout(10):
        send_started, allow_send = asyncio.Event(), asyncio.Event()
        router = Router(namespace="work")

        @router.ws.method()
        async def quick() -> int:
            return 42

        service = ServiceDefinition()
        service.socket("/ws", groups=[group_of(router)])

        def configure(socket, _):
            original = socket.send

            async def send(message):
                send_started.set()
                await allow_send.wait()
                await original(message)

            socket.send = send

        app = app_for(service)
        drain = await drain_of(app)
        async with InMemorySocketFactory(app, configure=configure) as factory:
            client = await factory("ws://test/ws")
            await client.send(request(1, "work.quick"))
            await send_started.wait()
            draining = asyncio.create_task(drain.drain(timeout_seconds=2))
            await asyncio.sleep(0)
            assert not draining.done()
            allow_send.set()
            assert json.loads(await client.recv())["result"] == 42
            await draining
            assert client.close_code == 1012


@pytest.mark.parametrize("draining", [False, True])
async def test_shutdown_cleans_subscription_while_another_request_is_stuck(draining):
    before = asyncio.all_tasks()
    subscribed, stopped, working = (asyncio.Event() for _ in range(3))
    router = Router(namespace="work")

    @router.ws.stream()
    async def events() -> AsyncIterator[int]:
        subscribed.set()
        try:
            await asyncio.Future()
            yield 1
        finally:
            stopped.set()

    @router.ws.method()
    async def slow() -> None:
        working.set()
        await asyncio.Future()

    service = ServiceDefinition()
    service.socket("/ws", groups=[group_of(router)])
    socket = InMemorySocket("/ws")
    options = ServeOptions()
    serving = asyncio.create_task(serve(service, socket, options))
    async with cancelling(serving), disconnected(socket):
        await asyncio.wait_for(socket.wait_handshake(), 1)
        client = socket.client
        await client.send(request(1, "work.events.open"))
        await asyncio.wait_for(subscribed.wait(), 1)
        await client.recv()
        await client.send(request(2))
        await asyncio.wait_for(working.wait(), 1)
        if draining:
            await options.drain.drain(timeout_seconds=0.2)
        else:
            serving.cancel()
        await asyncio.wait_for(asyncio.gather(serving, return_exceptions=True), 1)
        assert stopped.is_set()
        assert options.drain.connection_count == 0
    assert not asyncio.all_tasks() - before


async def test_blocked_flush_is_cancelled_at_grace_expiry(monkeypatch):
    async with asyncio.timeout(10):
        import fastapi_canon.websockets.drain as module

        send_started, send_cancelled, expired, timer_started = (
            asyncio.Event() for _ in range(4)
        )
        router = Router(namespace="work")

        @router.ws.method()
        async def quick() -> int:
            return 42

        service = ServiceDefinition()
        service.socket("/ws", groups=[group_of(router)])
        proxy = SimpleNamespace(**vars(asyncio))
        real_wait = asyncio.wait
        calls = 0

        async def wait(work, *, timeout):
            nonlocal calls
            calls += 1
            if calls == 1:
                timer_started.set()
                await expired.wait()
                return set(), set(work)
            return await real_wait(work, timeout=timeout)

        proxy.wait = wait
        monkeypatch.setattr(module, "asyncio", proxy)

        def configure(socket, _):
            async def send(message):
                send_started.set()
                try:
                    await asyncio.Future()
                finally:
                    send_cancelled.set()

            socket.send = send

        app = app_for(service)
        drain = await drain_of(app)
        async with InMemorySocketFactory(app, configure=configure) as factory:
            client = await factory("ws://test/ws")
            await client.send(request(1, "work.quick"))
            await send_started.wait()
            draining = asyncio.create_task(drain.drain(timeout_seconds=2))
            await timer_started.wait()
            expired.set()
            await draining
            assert send_cancelled.is_set()
            assert client.close_code == 1012
            assert drain.connection_count == 0


async def test_drain_rechecks_handshake_after_authentication_race():
    async with asyncio.timeout(10):
        entered, release = asyncio.Event(), asyncio.Event()

        class Login:
            pass

        @authenticated(
            denied=Error(error=PermissionError, status=401, code="login_required")
        )
        async def signed_in() -> Login:
            entered.set()
            await release.wait()
            return Login()

        service = ServiceDefinition()
        service.socket("/ws", groups=[group_of(Router(namespace="auth"))])
        app = app_for(service, requires=signed_in)
        drain = await drain_of(app)
        async with InMemorySocketFactory(app) as factory:
            opening = asyncio.create_task(factory("ws://test/ws"))
            await entered.wait()
            draining = asyncio.create_task(drain.drain(timeout_seconds=2))
            await asyncio.sleep(0)
            release.set()
            with pytest.raises(HandshakeRejected) as denied:
                await opening
            await draining
            assert denied.value.status_code == 503
            assert denied.value.close_code == 1013
            assert drain.connection_count == 0


async def test_disconnect_during_drain_preserves_peer_close_cause():
    async with asyncio.timeout(10):
        service, entered, _, cancelled = slow_service()
        app = app_for(service)
        drain = await drain_of(app)
        async with InMemorySocketFactory(app) as factory:
            client = await factory("ws://test/ws")
            await client.send(request(1))
            await entered.wait()
            draining = asyncio.create_task(drain.drain(timeout_seconds=2))
            await asyncio.sleep(0)
            await factory.sockets[0].client_disconnect(1001, "Going away")
            await draining
            assert cancelled.is_set()
            assert client.close_code == 1001
            assert client.close_reason == "Going away"
            assert drain.connection_count == 0


@pytest.mark.parametrize("kind", ["binary", "raw"])
async def test_long_lived_streams_close_with_restart_at_grace_expiry(kind, monkeypatch):
    async with asyncio.timeout(10):
        import fastapi_canon.websockets.drain as module

        entered, cancelled, expired, timer_started = (asyncio.Event() for _ in range(4))
        router = Router(namespace="streams")

        @binary_stream(group_of(router))
        async def frames() -> AsyncIterator[bytes]:
            entered.set()
            try:
                await asyncio.Future()
                yield b"frame"
            finally:
                cancelled.set()

        @socket_of(router)
        async def raw(socket: Inject[Socket]) -> None:
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        service = ServiceDefinition()
        if kind == "binary":
            service.stream("/stream", frames)
        else:
            service.socket("/stream", raw)
        proxy = SimpleNamespace(**vars(asyncio))
        real_wait = asyncio.wait
        calls = 0

        async def wait(work, *, timeout):
            nonlocal calls
            calls += 1
            if calls == 1:
                timer_started.set()
                await expired.wait()
                return set(), set(work)
            return await real_wait(work, timeout=timeout)

        proxy.wait = wait
        monkeypatch.setattr(module, "asyncio", proxy)
        app = app_for(service)
        drain = await drain_of(app)
        async with InMemorySocketFactory(app) as factory:
            client = await factory("ws://test/stream")
            await entered.wait()
            draining = asyncio.create_task(drain.drain(timeout_seconds=2))
            await timer_started.wait()
            expired.set()
            await draining
            assert cancelled.is_set()
            assert client.close_code == 1012
            assert drain.connection_count == 0


async def test_drain_endpoint_finishes_calls_before_uvicorn_stops():
    async with asyncio.timeout(10):
        service, entered, release, _ = slow_service()
        ready = asyncio.Event()
        operations = Router()

        @operations.post("/drain")
        async def stop(drain: Inject[Drain]) -> dict[str, bool]:
            await drain.drain(timeout_seconds=2)
            return {"drained": True}

        app = app_with(router_for(service), operations)

        class Server(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                ready.set()

        with sockets.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            server = Server(
                uvicorn.Config(
                    app,
                    ws="websockets-sansio",
                    log_level="error",
                    timeout_graceful_shutdown=2,
                )
            )
            async with uvicorn_running(server, listener), released(release):
                await asyncio.wait_for(ready.wait(), 5)
                drain = await drain_of(app)
                async with (
                    connect(f"ws://127.0.0.1:{port}/ws") as client,
                    httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as http,
                ):
                    await client.send(request(1))
                    await entered.wait()
                    draining = asyncio.create_task(http.post("/drain"))
                    while not drain.draining:
                        await asyncio.sleep(0)
                    with pytest.raises(InvalidStatus) as denied:
                        await connect(f"ws://127.0.0.1:{port}/ws")
                    assert denied.value.response.status_code == 503
                    release.set()
                    assert json.loads(await client.recv())["result"] == 42
                    with pytest.raises(ConnectionClosed) as closed:
                        await client.recv()
                    assert closed.value.rcvd.code == 1012
                    assert (await draining).json() == {"drained": True}
                    assert drain.connection_count == 0


async def test_application_shutdown_closes_open_connections_for_restart():
    async with asyncio.timeout(10):
        service, entered, _, cancelled = slow_service()
        app = app_for(service)
        async with InMemorySocketFactory(app) as factory:
            async with app.router.lifespan_context(app):
                client = await factory("ws://test/ws")
                await client.send(request(1))
                await entered.wait()
            assert cancelled.is_set()
            assert client.close_code == 1012


async def test_restarted_application_accepts_connections_again():
    async with asyncio.timeout(10):
        service, entered, release, _ = slow_service()
        app = app_for(service)
        async with app.router.lifespan_context(app):
            first = await drain_of(app)
        assert first.draining
        async with (
            app.router.lifespan_context(app),
            InMemorySocketFactory(app) as factory,
            released(release),
        ):
            client = await factory("ws://test/ws")
            await client.send(request(1))
            await entered.wait()
            release.set()
            assert json.loads(await client.recv())["result"] == 42


@pytest.mark.parametrize("timeout", [-1, float("inf"), float("nan"), True])
async def test_drain_rejects_invalid_timeout(timeout):
    with pytest.raises(ValueError, match="timeout"):
        await Drain().drain(timeout_seconds=timeout)
