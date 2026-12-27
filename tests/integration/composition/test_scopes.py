import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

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
from fastapi import APIRouter, Depends, FastAPI, WebSocket as FastAPIWebSocket
from fastapi.sse import EventSourceResponse
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from starlette.requests import HTTPConnection

from fastapi_canon import (
    Background,
    Composition,
    Error,
    Feature,
    Inject,
    Router,
    Scoped,
    ServiceScope,
    WebSocket,
    authenticated,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations import Peer
from fastapi_canon.integrations.webrtc import Send
from fastapi_canon.websockets import Socket
from tests.fixtures.webrtc import Viewer


@dataclass
class Resource:
    closed: bool = False


@dataclass(frozen=True)
class Cart:
    items: list[str] = field(default_factory=list)


class Carts(Provider):
    def __init__(self) -> None:
        super().__init__()
        self.loaded = asyncio.Event()
        self.opened = 0
        self.closed = 0

    @provide(scope=Scope.SESSION)
    async def cart(self) -> AsyncIterator[Cart]:
        self.opened += 1
        await self.loaded.wait()
        yield Cart()
        self.closed += 1


def test_overlapping_streams_open_fresh_scopes_with_their_own_actor() -> None:
    resources: list[Resource] = []
    resume = asyncio.Event()

    @dataclass(frozen=True, slots=True)
    class Actor:
        name: str

    class LoginRequired(Exception):
        pass

    @authenticated(denied=Error(error=LoginRequired, status=401, code="login_required"))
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

    router = Router(requires=signed_in, websocket=WebSocket("/ws"))

    @router.get("/events", response_class=EventSourceResponse)
    @router.ws.stream()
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

    app = Composition(
        features=[Feature(name="events", routers=[router], providers=[Services])]
    ).build(FastAPI())

    with (
        TestClient(app) as client,
        client.websocket_connect("/ws", headers={"cookie": "user=alice"}) as socket,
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


async def test_scoped_worker_uses_the_overridden_use_case() -> None:
    class Read:
        async def __call__(self) -> str:
            return "original"

    class Replacement(Read):
        async def __call__(self) -> str:
            return "replacement"

    background = Background()
    results: list[str] = []
    finished = asyncio.Event()

    @background.listener()
    async def listen(
        read: Inject[Scoped[Read]], services: Inject[ServiceScope[Read]]
    ) -> None:
        results.append(await read())
        async with services() as service:
            results.append(await service())
        finished.set()

    services = Provider(scope=Scope.REQUEST)
    services.provide(Read)
    replacement = Provider(scope=Scope.REQUEST)
    replacement.provide(Replacement, provides=Read)
    feature = Feature(name="jobs", providers=[services])
    composition = Composition(features=[feature], background=[background])
    app = composition.override(replacement).build(FastAPI())
    async with asyncio.timeout(5), app.router.lifespan_context(app):
        await finished.wait()
    assert results == ["replacement", "replacement"]


@pytest.mark.parametrize("override", [False, True])
async def test_scoped_alias_respects_explicit_component_bindings(
    override: bool,
) -> None:
    class Read:
        async def __call__(self) -> str:
            return "default"

    class Named(Read):
        async def __call__(self) -> str:
            return "named"

    class CustomScope(Provider):
        @provide(scope=Scope.APP)
        def custom(self, container: AsyncContainer) -> Scoped[Read]:
            return Scoped(container, Read, component="named")

        @provide(scope=Scope.APP)
        def services(self, container: AsyncContainer) -> ServiceScope[Read]:
            return ServiceScope(container, Read, component="named")

    services = Provider(scope=Scope.REQUEST)
    services.provide(Read)
    named = Provider(component="named", scope=Scope.REQUEST)
    named.provide(Named)
    named.alias(Named, provides=Read)
    providers = [services, named]
    if not override:
        providers.append(CustomScope())
    composition = Composition(features=[Feature(name="jobs", providers=providers)])
    if override:
        composition = composition.override(CustomScope)
    async with composition.container() as container:
        explicit = await container.get(Scoped[Read])
        automatic = await container.get(Scoped[Read], component="named")
        assert await explicit() == await automatic() == "named"
        readers = await container.get(ServiceScope[Read])
        linked = await container.get(ServiceScope[Read], component="named")
        async with readers() as first, linked() as second:
            assert isinstance(first, Named) and isinstance(second, Named)
            assert first is not second


@pytest.mark.parametrize("binding", ["missing", "action", "context"])
@pytest.mark.parametrize("scoped", [False, True])
def test_scoped_worker_rejects_unavailable_use_cases(
    binding: str, scoped: bool
) -> None:
    class Actor:
        pass

    @dataclass
    class Read:
        actor: Actor

        async def __call__(self) -> Actor:
            return self.actor

    services = Provider(scope=Scope.REQUEST)
    if binding == "context":
        services.from_context(Actor)
    else:
        services.provide(Actor)
    if binding != "missing":
        services.provide(
            Read, scope=Scope.ACTION if binding == "action" else Scope.REQUEST
        )
    background = Background()

    if scoped:

        @background.listener()
        async def listen(read: Inject[Scoped[Read]]) -> None:
            await read()
    else:

        @background.listener()
        async def listen_with_scope(readers: Inject[ServiceScope[Read]]) -> None:
            async with readers() as reader:
                await reader()

    feature = Feature(name="jobs", providers=[services])
    with pytest.raises(FeatureConfigurationError, match=r"listen.*APP"):
        Composition(features=[feature], background=[background]).build(FastAPI())


def test_scoped_requires_an_async_use_case_at_preflight() -> None:
    class Read:
        def __call__(self) -> str:
            return "sync"

    router = Router()

    @router.get("/read")
    async def read_value(read: Inject[Scoped[Read]]) -> str:
        raise AssertionError("Preflight must not call the endpoint")

    services = Provider(scope=Scope.REQUEST)
    services.provide(Read)
    feature = Feature(name="reads", routers=[router], providers=[services])
    report = Composition(features=[feature]).check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.providers.E003"]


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

    @dataclass
    class Worker:
        run: Scoped[UseCase]

    provider = Resources()
    provider.provide(UseCase, scope=Scope.REQUEST)
    provider.provide(Worker, scope=Scope.APP)
    feature = Feature(name="jobs", providers=[provider])
    async with (
        asyncio.timeout(5),
        Composition(features=[feature]).container() as container,
    ):
        scoped = (await container.get(Worker)).run
        assert await asyncio.gather(scoped(1), scoped(2)) == [2, 3]
        assert len(resources) == 2
        assert resources[0] is not resources[1]
        assert resources[0].closed and resources[1].closed
        assert await scoped(3) == 4
        assert len(resources) == 3 and resources[2].closed


@pytest.mark.parametrize(
    ("outcome", "raised"),
    [
        pytest.param("error", ValueError, id="error"),
        pytest.param("cancel", asyncio.CancelledError, id="cancel"),
        pytest.param("cleanup-error", (ValueError, ExceptionGroup), id="cleanup-error"),
    ],
)
async def test_scoped_unwinds_and_propagates_failures(
    outcome: str, raised: type[BaseException] | tuple[type[BaseException], ...]
) -> None:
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
        with pytest.raises(raised):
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


def test_websocket_short_scopes_share_only_the_current_session() -> None:
    sessions: list[int] = []
    closed: list[int] = []
    requests: list[Resource] = []

    @dataclass(frozen=True)
    class Session:
        number: int

    @dataclass(frozen=True)
    class Read:
        session: Session
        resource: Resource

        async def __call__(self) -> int:
            assert not self.resource.closed
            return self.session.number

    @dataclass(frozen=True)
    class Worker:
        reads: ServiceScope[Read]

    class Resources(Provider):
        worker = provide(Worker, scope=Scope.APP)
        read = provide(Read, scope=Scope.REQUEST)

        @provide(scope=Scope.SESSION)
        async def session(self) -> AsyncIterator[Session]:
            value = Session(len(sessions) + 1)
            sessions.append(value.number)
            yield value
            closed.append(value.number)

        @provide(scope=Scope.REQUEST)
        async def resource(self) -> AsyncIterator[Resource]:
            value = Resource()
            requests.append(value)
            yield value
            value.closed = True

    router = Router(websocket=WebSocket("/ws"))

    @router.ws.method()
    async def identify(
        session: Inject[Session],
        sessions_for_call: Inject[ServiceScope[Session]],
        reads: Inject[ServiceScope[Read]],
        read: Inject[Scoped[Read]],
        worker: Inject[Worker],
    ) -> list[int]:
        async with sessions_for_call() as current, reads() as service:
            observed = [session.number, current.number, await service()]
        async with worker.reads() as nested:
            return [*observed, await read(), await nested()]

    app = Composition(
        features=[Feature(name="chat", routers=[router], providers=[Resources])]
    ).build(FastAPI())
    request = {"jsonrpc": "2.0", "id": 1, "method": "identify"}
    with TestClient(app) as client, client.websocket_connect("/ws") as first:
        first.send_json(request)
        assert first.receive_json()["result"] == [1] * 5
        assert closed == []
        with client.websocket_connect("/ws") as second:
            second.send_json(request)
            assert second.receive_json()["result"] == [2] * 5
            first.send_json({**request, "id": 2})
            assert first.receive_json()["result"] == [1] * 5
            assert closed == []
        assert closed == [2]
    assert sessions == [1, 2]
    assert closed == [2, 1]
    assert len(requests) == 9
    assert all(value.closed for value in requests)


def test_parallel_calls_share_one_session_service() -> None:
    carts = Carts()
    router = Router(websocket=WebSocket("/ws"))

    @router.ws.method()
    async def add(item: str, cart: Inject[Cart]) -> int:
        cart.items.append(item)
        return len(cart.items)

    @router.ws.stream()
    async def watch(cart: Inject[Cart]) -> AsyncIterator[int]:
        yield len(cart.items)

    @router.ws.method()
    async def finish_loading() -> None:
        carts.loaded.set()

    @router.ws.method()
    async def show(cart: Inject[Cart]) -> list[str]:
        return cart.items

    app = Composition(
        features=[Feature(name="cart", routers=[router], providers=[carts])]
    ).build(FastAPI())
    calls = [
        ("add", {"item": "apple"}),
        ("add", {"item": "pear"}),
        ("add", {"item": "plum"}),
        ("watch.open", {}),
        ("finish_loading", {}),
    ]
    results = {}
    with TestClient(app) as client, client.websocket_connect("/ws") as socket:
        for number, (method, params) in enumerate(calls):
            socket.send_json(
                {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
            )
        while len(results) < len(calls):
            message = socket.receive_json()
            if "id" in message:
                results[message["id"]] = message["result"]
        socket.send_json({"jsonrpc": "2.0", "id": "show", "method": "show"})
        while (message := socket.receive_json()).get("id") != "show":
            pass
    assert [results[number] for number in range(3)] == [1, 2, 3]
    assert message["result"] == ["apple", "pear", "plum"]
    assert (carts.opened, carts.closed) == (1, 1)


@pytest.mark.parametrize("path", ["/socket", "/stream", "/websocket", "/webrtc"])
def test_parallel_scopes_share_one_session_service(path: str) -> None:
    carts = Carts()
    shared: list[bool] = []
    router = Router()

    async def load(scopes: ServiceScope[Cart]) -> Cart:
        async with scopes() as cart:
            return cart

    async def finish_loading() -> None:
        carts.loaded.set()

    async def compare(scopes: ServiceScope[Cart]) -> None:
        first, second, _ = await asyncio.gather(
            load(scopes), load(scopes), finish_loading()
        )
        shared.append(first is second)

    @router.socket("/socket")
    async def typed(socket: Inject[Socket], scopes: Inject[ServiceScope[Cart]]) -> None:
        await compare(scopes)
        await socket.send("done")

    @router.stream("/stream")
    async def frames(scopes: Inject[ServiceScope[Cart]]) -> AsyncIterator[bytes]:
        await compare(scopes)
        yield b"done"

    @router.websocket("/websocket")
    async def native(
        websocket: FastAPIWebSocket, scopes: Inject[ServiceScope[Cart]]
    ) -> None:
        await websocket.accept()
        await compare(scopes)
        await websocket.send_text("done")

    @router.webrtc("/webrtc", video=Send())
    async def watch(scopes: Inject[ServiceScope[Cart]]) -> AsyncIterator[Peer]:
        await compare(scopes)
        yield Viewer()

    app = Composition(
        features=[Feature(name="cart", routers=[router], providers=[carts])]
    ).build(FastAPI())
    with TestClient(app) as client, client.websocket_connect(path) as socket:
        assert socket.receive()["type"] == "websocket.send"
    assert shared == [True]
    assert (carts.opened, carts.closed) == (1, 1)
