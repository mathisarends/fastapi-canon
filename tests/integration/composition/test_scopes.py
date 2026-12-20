import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from dishka import (
    AsyncContainer,
    FromDishka,
    Provider,
    Scope,
    make_async_container,
    provide,
)
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Depends, FastAPI
from fastapi.sse import EventSourceResponse
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from starlette.requests import HTTPConnection

from fastapi_canon import APIRouter as CanonRouter
from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Inject,
    Scoped,
    ServiceScope,
    authenticated,
)
from fastapi_canon.integrations.websockets import WebSocketChannel


@dataclass
class Resource:
    closed: bool = False


def test_overlapping_streams_open_fresh_scopes_with_their_own_actor() -> None:
    resources: list[Resource] = []
    resume = asyncio.Event()

    @dataclass(frozen=True, slots=True)
    class Actor:
        name: str

    class LoginRequired(Exception):
        pass

    @authenticated(error=Error(LoginRequired, status=401, code="login_required"))
    async def signed_in(
        connection: HTTPConnection, resource: Inject[Resource]
    ) -> Actor:
        assert not resource.closed
        return Actor(connection.cookies["user"])

    @dataclass(frozen=True, slots=True)
    class Read:
        actor: Actor
        resource: Resource

        async def __call__(self) -> str:
            assert not self.resource.closed
            return self.actor.name

    class Services(Provider):
        read = provide(Read, scope=Scope.REQUEST)

        @provide(scope=Scope.REQUEST)
        async def resource(self) -> AsyncIterator[Resource]:
            resource = Resource()
            resources.append(resource)
            try:
                yield resource
            finally:
                resource.closed = True

        @provide(scope=Scope.APP)
        def reads(self, container: AsyncContainer) -> ServiceScope[Read]:
            return ServiceScope(container, Read)

        @provide(scope=Scope.APP)
        def scoped(self, container: AsyncContainer) -> Scoped[Read]:
            return Scoped(container, Read)

    router = CanonRouter(requires=signed_in)
    channel = WebSocketChannel()

    @router.get("/events", response_class=EventSourceResponse)
    @channel.stream()
    async def events(
        reads: Inject[ServiceScope[Read]], read: Inject[Scoped[Read]]
    ) -> AsyncIterator[str]:
        assert resources[-1].closed
        async with reads() as service:
            name = await service()
        assert service.resource.closed
        yield name
        if name == "alice":
            async with asyncio.timeout(5):
                await resume.wait()
        else:
            resume.set()
        yield await read()

    router.include_channel(channel, path="/rpc")
    app = Composition(
        features=[Feature(name="events", routers=[router], providers=[Services])]
    ).build(FastAPI())

    with (
        TestClient(app) as client,
        client.websocket_connect("/rpc", headers={"cookie": "user=alice"}) as socket,
    ):
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "events.open"})
        assert "streamId" in socket.receive_json()["result"]
        assert socket.receive_json()["params"]["payload"] == "alice"
        assert len(resources) == 2 and all(resource.closed for resource in resources)

        response = client.get("/events", headers={"cookie": "user=bob"})
        assert "canon.complete" in response.text
        assert response.text.count('"bob"') == 2
        assert socket.receive_json()["params"]["payload"] == "alice"
        assert len(resources) == 6 and all(resource.closed for resource in resources)


async def test_scoped_calls_have_independent_resources_and_close_before_return() -> (
    None
):
    resources: list[Resource] = []
    entered = 0
    both_entered = asyncio.Event()

    class Resources(Provider):
        @provide(scope=Scope.REQUEST)
        async def resource(self) -> AsyncIterator[Resource]:
            resource = Resource()
            resources.append(resource)
            try:
                yield resource
            finally:
                resource.closed = True

    class UseCase:
        def __init__(self, resource: Resource) -> None:
            self.resource = resource

        async def __call__(self, value: int) -> int:
            nonlocal entered
            entered += 1
            if entered == 2:
                both_entered.set()
            await both_entered.wait()
            assert not self.resource.closed
            return value + 1

    provider = Resources()
    provider.provide(UseCase, scope=Scope.REQUEST)
    async with asyncio.timeout(5), make_async_container(provider) as container:
        scoped = Scoped(container, UseCase)
        assert await asyncio.gather(scoped(1), scoped(2)) == [2, 3]
        assert len(resources) == 2
        assert resources[0] is not resources[1]
        assert resources[0].closed and resources[1].closed
        assert await scoped(3) == 4
        assert len(resources) == 3 and resources[2].closed


@pytest.mark.parametrize("outcome", ["error", "cancel", "cleanup-error"])
async def test_scoped_unwinds_and_propagates_failures(outcome: str) -> None:
    resources: list[Resource] = []
    started = asyncio.Event()

    class Resources(Provider):
        @provide(scope=Scope.REQUEST)
        async def resource(self) -> AsyncIterator[Resource]:
            resource = Resource()
            resources.append(resource)
            try:
                yield resource
            finally:
                resource.closed = True
                if outcome == "cleanup-error":
                    raise ValueError("cleanup failed")

    class UseCase:
        def __init__(self, resource: Resource) -> None:
            self.resource = resource

        async def __call__(self) -> int:
            started.set()
            if outcome == "cancel":
                await asyncio.Event().wait()
            if outcome == "error":
                raise ValueError("use case failed")
            return 1

    provider = Resources()
    provider.provide(UseCase, scope=Scope.REQUEST)
    async with asyncio.timeout(5), make_async_container(provider) as container:
        task = asyncio.create_task(Scoped(container, UseCase)())
        await started.wait()
        if outcome == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises((ValueError, ExceptionGroup)):
                await task
        assert len(resources) == 1 and resources[0].closed


async def test_routes_declared_before_build_share_the_request_scope() -> None:
    resources: list[Resource] = []
    calls: list[str] = []

    class Resources(Provider):
        @provide(scope=Scope.REQUEST)
        async def resource(self) -> AsyncIterator[Resource]:
            resource = Resource()
            resources.append(resource)
            try:
                yield resource
            finally:
                resource.closed = True

    async def prerequisite() -> None:
        calls.append("dependency")

    app = FastAPI(dependencies=[Depends(prerequisite, use_cache=False)])
    included = APIRouter(prefix="/included")

    @app.get("/direct")
    @inject
    async def direct(resource: FromDishka[Resource]) -> bool:
        return resource.closed

    @included.get("/nested")
    @inject
    async def nested(resource: FromDishka[Resource]) -> bool:
        return resource.closed

    app.include_router(included)
    Composition(features=[Feature(name="resources", providers=[Resources()])]).build(
        app
    )

    async with (
        asyncio.timeout(5),
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        assert (await client.get("/direct")).json() is False
        assert (await client.get("/included/nested")).json() is False
    assert len(resources) == 2
    assert all(resource.closed for resource in resources)
    assert calls == ["dependency", "dependency"]
