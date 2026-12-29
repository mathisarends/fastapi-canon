import asyncio
from collections.abc import AsyncIterator, Callable

import pytest
from dishka import Provider, Scope
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_canon import Composition, Feature, Inject, Router, WebSocket, public
from fastapi_canon.errors import ContainerUnavailableError, FeatureConfigurationError
from fastapi_canon.testing import WebSocketTestClient
from fastapi_canon.websockets import Drain


class Settings:
    pass


def websocket_feature(path: str = "/ws") -> Feature:
    system = Router(namespace="system", websocket=WebSocket(path, requires=public))

    @system.ws.method(requires=public)
    async def ping() -> str:
        return "pong"

    return Feature(name=path.strip("/"), routers=[system])


def operations_feature() -> Feature:
    router = Router(requires=public)

    @router.get("/connections")
    async def connections(drain: Inject[Drain]) -> int:
        return drain.connection_count

    @router.post("/drain")
    async def stop(drain: Inject[Drain]) -> None:
        await drain.drain(timeout_seconds=0)

    return Feature(name="operations", routers=[router])


def provider_of(source: Callable[[], object], provides: type) -> Provider:
    provider = Provider(scope=Scope.APP)
    provider.provide(source, provides=provides)
    return provider


def test_an_endpoint_drains_the_connections_of_every_feature() -> None:
    app = Composition(
        features=[
            websocket_feature("/tasks"),
            websocket_feature("/chat"),
            operations_feature(),
        ]
    ).build(FastAPI())
    ping = {"jsonrpc": "2.0", "id": 1, "method": "system.ping"}
    with (
        TestClient(app) as client,
        client.websocket_connect("/tasks") as tasks,
        client.websocket_connect("/chat") as chat,
    ):
        for websocket in (tasks, chat):
            websocket.send_json(ping)
            assert websocket.receive_json()["result"] == "pong"
        assert client.get("/connections").json() == 2
        assert client.post("/drain").status_code == 200
        closes = [websocket.receive() for websocket in (tasks, chat)]
        assert client.get("/connections").json() == 0
    assert [close["code"] for close in closes] == [1012, 1012]


def test_each_application_owns_its_drain() -> None:
    composition = Composition(features=[websocket_feature(), operations_feature()])
    stopped, running = (composition.build(FastAPI()) for _ in range(2))

    async def scenario() -> str:
        drain = await stopped.state.dishka_container.get(Drain)
        await drain.drain(timeout_seconds=0)
        async with WebSocketTestClient(running, "/ws") as websocket:
            return await websocket.request("system.ping")

    assert asyncio.run(scenario()) == "pong"


def test_for_test_keeps_the_drain_without_the_socket_feature() -> None:
    settings = Feature(name="settings", providers=[provider_of(Settings, Settings)])
    composition = Composition(
        features=[settings, websocket_feature(), operations_feature()]
    )
    app = composition.for_test(features=["operations"]).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/connections").json() == 0


def test_a_feature_cannot_bind_a_second_drain() -> None:
    feature = Feature(name="own", providers=[provider_of(Drain, Drain)])
    composition = Composition(features=[feature, websocket_feature()])
    with pytest.raises(FeatureConfigurationError, match="feature 'own' also binds"):
        composition.build(FastAPI())


def test_an_override_replaces_the_drain() -> None:
    drain = Drain()
    composition = Composition(features=[websocket_feature(), operations_feature()])
    app = composition.override(provider_of(lambda: drain, Drain)).build(FastAPI())
    with TestClient(app) as client, client.websocket_connect("/ws"):
        assert client.get("/connections").json() == 1
        assert drain.connection_count == 1


def test_a_socket_outside_a_composition_names_the_missing_step() -> None:
    router = Router(requires=public)

    @router.stream("/frames")
    async def frames() -> AsyncIterator[bytes]:
        yield b"frame"

    app = FastAPI()
    app.include_router(router)
    with (
        TestClient(app) as client,
        pytest.raises(ContainerUnavailableError, match="needs a Composition"),
        client.websocket_connect("/frames"),
    ):
        pass


def test_an_application_without_sockets_or_providers_has_no_container() -> None:
    router = Router(requires=public)

    @router.get("/health")
    async def health() -> str:
        return "ok"

    app = Composition(features=[Feature(name="health", routers=[router])]).build(
        FastAPI()
    )
    assert TestClient(app).get("/health").json() == "ok"
    assert not hasattr(app.state, "dishka_container")
