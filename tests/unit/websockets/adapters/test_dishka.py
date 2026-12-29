import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, cast

import pytest
from dishka import Provider, Scope, from_context, provide
from fastapi import FastAPI, WebSocket as FastAPIWebSocket
from fastapi.testclient import TestClient

from fastapi_canon import (
    Composition,
    Feature,
    Gate,
    Inject,
    Router,
    Scoped,
    gate,
    public,
)
from fastapi_canon.integration import SessionLock
from fastapi_canon.websockets import Socket
from fastapi_canon.websockets.adapters.dishka import DishkaResolver
from fastapi_canon.websockets.definition import ServiceDefinition
from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websockets import app_with, router_for


@dataclass(frozen=True)
class Owner:
    id: int


@dataclass(frozen=True)
class Streamer:
    owner: Owner


@dataclass(frozen=True)
class Owners:
    offset: int


@dataclass(frozen=True)
class Tenant:
    name: str


@dataclass(frozen=True)
class Connection:
    identifier: str


class Service:
    pass


class Container:
    def __init__(self, values: dict[type[object], object]) -> None:
        self.values = values
        self.calls: list[dict[str, Any]] = []
        self.child: Container | None = None
        self.exited = False

    async def get[DependencyT](self, dependency: type[DependencyT]) -> DependencyT:
        return cast(DependencyT, self.values[dependency])

    @asynccontextmanager
    async def __call__(self, **kwargs: Any) -> AsyncGenerator["Container", None]:
        self.calls.append(kwargs)
        assert self.child is not None
        try:
            yield self.child
        finally:
            self.exited = True


async def test_dishka_resolver_maps_connection_and_call_scopes_to_containers() -> None:
    service = Service()
    request = Container({Service: service})
    session = Container({})
    session.child = request
    root = Container({})
    root.child = session
    connection = Connection("session-1")
    resolver = DishkaResolver(root)  # type: ignore[arg-type]  # Fake stands in for AsyncContainer.

    async with resolver.enter_connection({Connection: connection}) as connected:
        assert isinstance(connected, DishkaResolver)
        async with connected.enter_scope() as scoped:
            assert await scoped.resolve(Service) is service
        assert session.exited
    assert root.exited

    assert root.calls == [
        {
            "context": {Connection: connection},
            "lock_factory": SessionLock,
            "scope": Scope.SESSION,
        }
    ]
    assert session.calls == [{}]


def owners_app(router: Router, released: list[int] | None = None) -> FastAPI:
    class Resources(Provider):
        owner = from_context(Owner, scope=Scope.SESSION)

        @provide(scope=Scope.APP)
        def owners(self) -> Owners:
            return Owners(100)

        @provide(scope=Scope.SESSION)
        async def streamer(self, owner: Owner) -> AsyncIterator[Streamer]:
            try:
                yield Streamer(owner)
            finally:
                if released is not None:
                    released.append(owner.id)

    feature = Feature(name="owners", routers=[router], providers=[Resources()])
    return Composition(features=[feature]).build(FastAPI())


def test_applications_sharing_a_router_use_their_own_container() -> None:
    channel = Router(requires=public, namespace="demo")

    @channel.ws.method()
    async def name(tenant: Inject[Tenant]) -> str:
        return tenant.name

    mounted_service = ServiceDefinition()
    mounted_service.socket("/ws", groups=[group_of(channel)])
    router = router_for(mounted_service)

    names = []
    for tenant in (Tenant("first"), Tenant("second")):
        app = app_with(router, services=[tenant])
        with (
            TestClient(app) as client,
            client.websocket_connect("/ws") as websocket,
        ):
            websocket.send_json({"jsonrpc": "2.0", "id": 1, "method": "demo.name"})
            names.append(websocket.receive_json()["result"])
    assert names == ["first", "second"]


@gate()
async def open_owner(owner_id: int, owners: Inject[Owners]) -> Owner:
    return Owner(owners.offset + owner_id)


@gate()
async def open_owner_from_socket(
    websocket: FastAPIWebSocket, owners: Inject[Owners]
) -> Owner:
    return Owner(owners.offset + int(websocket.path_params["owner_id"]))


@pytest.mark.parametrize("requires", [open_owner, open_owner_from_socket])
def test_gates_inject_services_and_the_websocket(requires: Gate) -> None:
    router = Router()

    @router.stream("/owners/{owner_id}", requires=requires)
    async def frames(
        owner: Inject[Owner],
        streamer: Inject[Streamer],
        streams: Inject[Scoped[Streamer]],
    ) -> AsyncIterator[bytes]:
        async with streams.open() as current:
            assert current is streamer
            assert current.owner is owner
        yield str(owner.id).encode()

    with (
        TestClient(owners_app(router)) as client,
        client.websocket_connect("/owners/7") as websocket,
    ):
        assert websocket.receive_bytes() == b"107"


def test_providers_receive_the_gate_value_in_one_session_per_connection() -> None:
    opened: list[Owner] = []
    streamed: list[Streamer] = []
    released: list[int] = []

    @gate()
    async def prepare(owner_id: int) -> Owner:
        opened.append(Owner(owner_id))
        return opened[-1]

    router = Router()

    @router.socket("/owners/{owner_id}", requires=prepare)
    async def handler(
        socket: Inject[Socket],
        owner: Inject[Owner],
        streamer: Inject[Streamer],
        other: Inject[Streamer],
        streams: Inject[Scoped[Streamer]],
    ) -> None:
        async with streams.open() as current:
            assert current is streamer
        assert streamer.owner is owner is opened[-1]
        assert other is streamer
        streamed.append(streamer)
        await socket.send(str(owner.id))

    with TestClient(owners_app(router, released)) as client:
        for owner_id in (7, 8):
            with client.websocket_connect(f"/owners/{owner_id}") as websocket:
                assert websocket.receive_text() == str(owner_id)
                assert websocket.receive()["code"] == 1000
    assert streamed[0] is not streamed[1]
    assert released == [7, 8]


async def test_service_session_stays_with_its_app_and_expires_on_disconnect() -> None:
    class Resources(Provider):
        service = provide(Service, scope=Scope.SESSION)

    resume = asyncio.Event()
    application = Composition(features=[Feature(name="chat", providers=[Resources])])
    async with (
        asyncio.timeout(5),
        application.container() as root,
        application.container() as other,
        asyncio.TaskGroup() as group,
    ):
        scopes = await root.get(Scoped[Service])
        elsewhere = await other.get(Scoped[Service])

        async def detached() -> Service:
            await resume.wait()
            async with scopes.open() as resource:
                return resource

        async with DishkaResolver(root).enter_connection({}) as connected:
            direct = await connected.resolve(Service)
            async with scopes.open() as resource, elsewhere.open() as separate:
                assert resource is direct
                assert separate is not direct
            delayed = group.create_task(detached())
        resume.set()
    assert delayed.result() is not direct


async def test_session_providers_open_scopes_in_child_tasks() -> None:
    opened: list[Tenant] = []

    @dataclass(frozen=True)
    class Reader:
        tenant: Tenant

    @dataclass(frozen=True)
    class Report:
        tenants: tuple[Tenant, Tenant]

    class Resources(Provider):
        reader = provide(Reader, scope=Scope.REQUEST)

        @provide(scope=Scope.SESSION)
        async def tenant(self) -> Tenant:
            opened.append(Tenant("first"))
            await asyncio.sleep(0)
            return opened[-1]

        @provide(scope=Scope.SESSION)
        async def report(self, readers: Scoped[Reader]) -> Report:
            async def read() -> Tenant:
                async with readers.open() as reader:
                    return reader.tenant

            first, second = await asyncio.gather(read(), read())
            return Report((first, second))

    application = Composition(features=[Feature(name="chat", providers=[Resources])])
    async with (
        asyncio.timeout(5),
        application.container() as root,
        DishkaResolver(root).enter_connection({}) as connected,
    ):
        report, tenant = await asyncio.gather(
            connected.resolve(Report), connected.resolve(Tenant)
        )
    assert all(item is tenant for item in report.tenants)
    assert len(opened) == 1


@pytest.mark.parametrize("interruption", ["failure", "cancellation"])
async def test_waiting_call_opens_the_service_after_an_interrupted_call(
    interruption: str,
) -> None:
    started = asyncio.Event()
    interrupt = asyncio.Event()
    lifecycle: list[str] = []

    class Resources(Provider):
        @provide(scope=Scope.SESSION)
        async def service(self) -> AsyncIterator[Service]:
            lifecycle.append("opening")
            if not started.is_set():
                started.set()
                await interrupt.wait()
                raise ConnectionError
            yield Service()
            lifecycle.append("closed")

    application = Composition(features=[Feature(name="chat", providers=[Resources])])
    async with (
        asyncio.timeout(5),
        application.container() as root,
        DishkaResolver(root).enter_connection({}) as connected,
    ):
        first = asyncio.create_task(connected.resolve(Service))
        await started.wait()
        waiting = asyncio.create_task(connected.resolve(Service))
        await asyncio.sleep(0)
        assert lifecycle == ["opening"]
        if interruption == "failure":
            interrupt.set()
        else:
            first.cancel()
        with pytest.raises((ConnectionError, asyncio.CancelledError)):
            await first
        assert await waiting is await connected.resolve(Service)
    assert lifecycle == ["opening", "opening", "closed"]


async def test_connections_open_their_services_independently() -> None:
    started = asyncio.Event()
    resume = asyncio.Event()

    class Resources(Provider):
        connection = from_context(Connection, scope=Scope.SESSION)

        @provide(scope=Scope.SESSION)
        async def tenant(self, connection: Connection) -> Tenant:
            if connection.identifier == "slow":
                started.set()
                await resume.wait()
            return Tenant(connection.identifier)

    application = Composition(features=[Feature(name="chat", providers=[Resources])])
    async with (
        asyncio.timeout(5),
        application.container() as root,
        DishkaResolver(root).enter_connection({Connection: Connection("slow")}) as slow,
        DishkaResolver(root).enter_connection({Connection: Connection("fast")}) as fast,
    ):
        waiting = asyncio.create_task(slow.resolve(Tenant))
        await started.wait()
        assert await fast.resolve(Tenant) == Tenant("fast")
        assert not waiting.done()
        resume.set()
        assert await waiting == Tenant("slow")
