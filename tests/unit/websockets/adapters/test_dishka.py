from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, cast

import pytest
from dishka import Provider, Scope, from_context, make_async_container, provide
from fastapi import FastAPI
from fastapi import WebSocket as FastAPIWebSocket
from fastapi.testclient import TestClient
from fastapi_canon import Composition, Feature, Inject, Router
from fastapi_canon.websockets import Socket, WebSocketNamespace
from fastapi_canon.websockets.adapters.dishka import DishkaResolver
from fastapi_canon.websockets.definition import RpcDefinition
from tests.fixtures.websockets import app_for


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

    assert root.calls == [{"context": {Connection: connection}, "scope": Scope.SESSION}]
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


def test_connections_use_the_app_container_installed_at_connection_time() -> None:
    channel = WebSocketNamespace("demo")

    @channel.method()
    async def name(tenant: Inject[Tenant]) -> str:
        return tenant.name

    rpc = RpcDefinition()
    rpc.socket("/rpc", namespaces=(channel,))
    app = app_for(rpc, Tenant("first"))
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: Tenant("second"), provides=Tenant)

    names = []
    with TestClient(app) as client:
        for container in (
            app.state.dishka_container,
            make_async_container(provider),
        ):
            app.state.dishka_container = container
            with client.websocket_connect("/rpc") as websocket:
                websocket.send_json({"jsonrpc": "2.0", "id": 1, "method": "demo.name"})
                names.append(websocket.receive_json()["result"])
    assert names == ["first", "second"]


async def open_owner(owner_id: int, owners: Inject[Owners]) -> Owner:
    return Owner(owners.offset + owner_id)


async def open_owner_from_socket(
    websocket: FastAPIWebSocket, owners: Inject[Owners]
) -> Owner:
    return Owner(owners.offset + int(websocket.path_params["owner_id"]))


@pytest.mark.parametrize("context", [open_owner, open_owner_from_socket])
def test_context_functions_inject_services_and_the_websocket(context: Any) -> None:
    router = Router()

    @router.stream("/owners/{owner_id}", context=context)
    async def frames(owner: Inject[Owner]) -> AsyncIterator[bytes]:
        yield str(owner.id).encode()

    with (
        TestClient(owners_app(router)) as client,
        client.websocket_connect("/owners/7") as websocket,
    ):
        assert websocket.receive_bytes() == b"107"


def test_providers_receive_the_context_in_one_session_per_connection() -> None:
    contexts: list[Owner] = []
    streamed: list[Streamer] = []
    released: list[int] = []

    async def prepare(owner_id: int) -> Owner:
        contexts.append(Owner(owner_id))
        return contexts[-1]

    router = Router()

    @router.socket("/owners/{owner_id}", context=prepare)
    async def handler(
        socket: Inject[Socket],
        owner: Inject[Owner],
        streamer: Inject[Streamer],
        other: Inject[Streamer],
    ) -> None:
        assert streamer.owner is owner is contexts[-1]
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
