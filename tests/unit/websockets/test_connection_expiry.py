import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import time

import fastapi_canon.websockets.connection as module
import pytest
from fastapi_canon import Error, Inject, WebSocketNamespace, authenticated
from fastapi_canon.routing import GateScope
from fastapi_canon.websockets import (
    Connection,
    ConnectionClose,
    Middleware,
    Socket,
)
from fastapi_canon.websockets.definition import RpcDefinition
from fastapi_canon.websockets.options import ServeOptions
from fastapi_canon.websockets.testing import InMemorySocket, InMemorySocketFactory
from starlette.requests import HTTPConnection

from tests.fixtures.lifetimes import cancelling
from tests.fixtures.rpc import socket_of
from tests.fixtures.websockets import app_for
from tests.unit.websockets.tasks import TrackedApp, serve

FUTURE = 4_000_000_000


class Login:
    pass


class Timer:
    def __init__(self, timestamp, callback):
        self.timestamp = timestamp
        self.callback = callback
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


@pytest.fixture
def expiry_clock(monkeypatch):
    timers = asyncio.Queue()

    def schedule(timestamp, callback):
        timer = Timer(timestamp, callback)
        timers.put_nowait(timer)
        return timer

    # smelt: ignore-next[tests/private-access] -- fires expiry on demand
    monkeypatch.setattr(module, "_schedule_expiry", schedule)
    return timers


def expiring_app(*, middleware=()):
    channel = WebSocketNamespace("expiry")

    @channel.method()
    async def ping() -> str:
        return "pong"

    @channel.stream()
    async def frames() -> AsyncIterator[bytes]:
        await asyncio.Future()
        yield b"frame"

    @socket_of(channel)
    async def raw(socket: Inject[Socket]) -> None:
        await asyncio.Future()

    @authenticated(
        error=Error(error=PermissionError, status=401, code="login_required"),
        expires_at=lambda login: FUTURE,
    )
    async def signed_in() -> Login:
        return Login()

    service = RpcDefinition(middleware=middleware)
    service.socket("/rpc", namespaces=[channel])
    service.stream("/binary", frames)
    service.socket("/raw", raw)
    return TrackedApp(app_for(service, requires=signed_in))


def app_expired_by_handler(timestamp):
    @socket_of(WebSocketNamespace("expiry"))
    async def raw(socket: Inject[Socket], connection: Inject[Connection]) -> None:
        connection.expire_at(timestamp)
        await asyncio.Future()

    service = RpcDefinition()
    service.socket("/raw", raw)
    return TrackedApp(app_for(service))


@asynccontextmanager
async def served(app, path):
    async with InMemorySocketFactory(app) as factory:
        client = await asyncio.wait_for(factory(f"ws://test{path}"), 1)
        yield client, app.tasks[0]


@pytest.mark.parametrize("path", ["/rpc", "/binary", "/raw"])
async def test_expiry_closes_every_endpoint_with_exact_reason(path, expiry_clock):
    before = asyncio.all_tasks()
    opened, closed = asyncio.Queue(), []

    class Instrumentation(Middleware):
        async def connection_opened(self, connection):
            opened.put_nowait(connection)

        @asynccontextmanager
        async def connection(self, scope):
            try:
                yield
            finally:
                closed.append(scope.connection)

    app = expiring_app(middleware=[Instrumentation()])
    async with served(app, path) as (client, serving):
        connection = await opened.get()
        timer = await expiry_clock.get()
        assert connection.expires_at == timer.timestamp == FUTURE
        timer.callback()
        await asyncio.wait_for(serving, 1)
        assert client.close_code == 1008
        assert client.close_reason == "credentials_expired"
        assert closed[0].close_code == ConnectionClose.POLICY_VIOLATION
        assert closed[0].close_reason == "credentials_expired"
        assert connection._expiry_timer is None
    assert not asyncio.all_tasks() - before


async def test_past_expiry_is_immediate_and_reported():
    async with served(app_expired_by_handler(0), "/raw") as (client, serving):
        await asyncio.wait_for(serving, 1)
        assert client.server_socket.accepted
        assert client.close_code == 1008
        assert client.close_reason == "credentials_expired"


async def test_expiry_can_be_renewed_or_removed_and_disconnect_cancels_timer(
    expiry_clock,
):
    opened = asyncio.Queue()

    class Instrumentation(Middleware):
        async def connection_opened(self, connection):
            opened.put_nowait(connection)

    app = expiring_app(middleware=[Instrumentation()])
    async with served(app, "/rpc") as (client, serving):
        connection = await opened.get()
        first = await expiry_clock.get()
        connection.expire_at(2000)
        second = await expiry_clock.get()
        assert first.cancelled and second.timestamp == 2000
        connection.expires_at = None
        assert second.cancelled and connection._expiry_timer is None
        connection.expire_at(3000)
        third = await expiry_clock.get()
        await client.close()
        await asyncio.wait_for(serving, 1)
        assert third.cancelled and connection._expiry_timer is None
        third.callback()
        assert client.close_code == 1000


async def test_expiry_waits_for_the_wall_clock_deadline():
    deadline = (
        time() + 0.2
    )  # smelt: ignore[tests/nondeterministic-data] -- tests the wall-clock deadline
    app = app_expired_by_handler(deadline)
    async with served(app, "/raw") as (client, serving):
        await asyncio.wait_for(serving, 5)
        # smelt: ignore-next[tests/nondeterministic-data] -- wall-clock deadline
        assert time() >= deadline - 0.05
        assert client.close_code == 1008


@pytest.mark.parametrize("timestamp", [True, float("nan"), float("inf"), "token"])
def test_invalid_expiry_rejected(timestamp):
    connection = Connection.create("rpc", InMemorySocket("/rpc"))
    with pytest.raises(ValueError, match="Unix timestamp"):
        connection.expire_at(timestamp)
    assert connection.expires_at is None


@pytest.mark.parametrize(
    ("path", "phase"),
    [
        (path, phase)
        for path in ("/rpc", "/binary", "/raw")
        for phase in ("activity", "connection")
    ]
    + [("/binary", "dependency"), ("/raw", "dependency")],
)
async def test_expiry_interrupts_accepted_connection_initialization(
    path, phase, expiry_clock
):
    entered, cleaned = asyncio.Event(), asyncio.Event()
    before = asyncio.all_tasks()

    async def block():
        entered.set()
        try:
            await asyncio.Future()
        finally:
            cleaned.set()

    class Dependency:
        pass

    class Resolver:
        @asynccontextmanager
        async def enter_connection(self, values):
            if phase == "connection":
                await block()
            yield self

        async def resolve(self, dependency):
            assert dependency is Dependency
            await block()

    class Instrumentation(Middleware):
        async def connection_opened(self, connection):
            if phase == "activity":
                await block()

    channel = WebSocketNamespace("expiry")

    @channel.stream()
    async def frames(dependency: Inject[Dependency]) -> AsyncIterator[bytes]:
        raise AssertionError("Expired connection must not start a stream")
        yield b""

    @socket_of(channel)
    async def raw(socket: Inject[Socket], dependency: Inject[Dependency]) -> None:
        raise AssertionError("Expired connection must not start a handler")

    service = RpcDefinition(middleware=[Instrumentation()])
    service.socket("/rpc", namespaces=[channel])
    service.stream("/binary", frames)
    service.socket("/raw", raw)
    socket = InMemorySocket(path)
    gates = GateScope(HTTPConnection({"type": "websocket"}))
    gates.expires_at = FUTURE
    options = ServeOptions(resolver=Resolver(), context={GateScope: gates})
    serving = asyncio.create_task(serve(service, socket, options))
    async with cancelling(serving):
        await asyncio.wait_for(entered.wait(), 1)
        (await expiry_clock.get()).callback()
        await asyncio.wait_for(serving, 1)
        assert cleaned.is_set()
        assert socket.client.close_code == 1008
        assert socket.client.close_reason == "credentials_expired"
        assert not serving.cancelled()
        assert not asyncio.all_tasks() - before
