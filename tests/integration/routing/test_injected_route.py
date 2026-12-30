import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import Annotated

import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import DishkaRoute, FromDishka, inject, setup_dishka
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from fastapi_canon import (
    Application,
    Feature,
    Inject,
    Router,
    inspect_app,
)
from fastapi_canon.errors import FeatureConfigurationError


class Store:
    def __init__(self, identifier: int) -> None:
        self.identifier = identifier


class Clock:
    def now(self) -> str:
        return "noon"


class Lifecycle:
    def __init__(self) -> None:
        self.opened: list[int] = []
        self.closed: list[int] = []

    def provider(self) -> Provider:
        lifecycle = self

        class Services(Provider):
            @provide(scope=Scope.REQUEST)
            async def store(self) -> AsyncIterator[Store]:
                identifier = len(lifecycle.opened) + 1
                lifecycle.opened.append(identifier)
                try:
                    yield Store(identifier)
                finally:
                    lifecycle.closed.append(identifier)

            @provide(scope=Scope.APP)
            def clock(self) -> Clock:
                return Clock()

        return Services()


def compose(router: Router, lifecycle: Lifecycle) -> FastAPI:
    return Application(
        features=[
            Feature(name="tasks", routers=[router], providers=[lifecycle.provider()])
        ]
    ).build(FastAPI())


def test_async_endpoints_resolve_both_markers_in_one_request_scope() -> None:
    lifecycle = Lifecycle()
    router = Router(prefix="/tasks")

    @router.get("/{task_id}")
    async def read(
        task_id: int,
        store: Inject[Store],
        same_store: FromDishka[Store],
        clock: Inject[Clock],
    ) -> dict[str, object]:
        return {
            "task": task_id,
            "store": store.identifier,
            "shared": store is same_store,
            "time": clock.now(),
        }

    app = compose(router, lifecycle)
    with TestClient(app) as client:
        first = client.get("/tasks/7").json()
        second = client.get("/tasks/8").json()

    assert first == {"task": 7, "store": 1, "shared": True, "time": "noon"}
    assert second["store"] == 2
    assert lifecycle.closed == [1, 2]


def test_sync_endpoints_resolve_injected_parameters() -> None:
    lifecycle = Lifecycle()
    router = Router()

    @router.get("/store")
    def read(store: Inject[Store], clock: FromDishka[Clock]) -> str:
        return f"{store.identifier} at {clock.now()}"

    app = compose(router, lifecycle)
    with TestClient(app) as client:
        assert client.get("/store").json() == "1 at noon"
    assert lifecycle.closed == [1]


def test_sse_generators_resolve_injected_parameters_without_inject() -> None:
    lifecycle = Lifecycle()
    router = Router()

    @router.sse.get("/events")
    async def events(clock: Inject[Clock]) -> AsyncIterator[str]:
        yield clock.now()

    app = compose(router, lifecycle)
    with TestClient(app) as client:
        response = client.get("/events")

    assert 'data: "noon"' in response.text
    assert "event: canon.complete" in response.text


def test_injected_parameters_are_absent_from_the_public_contract() -> None:
    router = Router()

    @router.get("/items/{item_id}")
    async def read(item_id: int, request: Request, store: Inject[Store]) -> int:
        assert request.url.path == f"/items/{item_id}"
        return store.identifier

    app = compose(router, Lifecycle())
    operation = app.openapi()["paths"]["/items/{item_id}"]["get"]
    with TestClient(app) as client:
        assert client.get("/items/3").json() == 1

    assert [parameter["name"] for parameter in operation["parameters"]] == ["item_id"]
    assert "requestBody" not in operation


@pytest.mark.parametrize("annotated", [False, True])
def test_http_injection_reuses_the_declared_request(annotated: bool) -> None:
    lifecycle = Lifecycle()
    router = Router()

    async def read(request: Request, store: Inject[Store]) -> dict[str, object]:
        return {"path": request.url.path, "store": store.identifier}

    if annotated:
        read.__annotations__["request"] = Annotated[Request, "request metadata"]
    router.get("/request")(read)
    app = compose(router, lifecycle)
    with TestClient(app) as client:
        response = client.get("/request")
    assert response.status_code == 200
    assert response.json() == {"path": "/request", "store": 1}
    assert lifecycle.closed == [1]


@pytest.mark.parametrize("injected", [False, True])
def test_sse_reuses_an_annotated_request(injected: bool) -> None:
    router = Router()

    async def plain(
        request: Annotated[Request, "request metadata"],
    ) -> AsyncIterator[str]:
        yield request.url.path

    async def with_clock(
        request: Annotated[Request, "request metadata"], clock: Inject[Clock]
    ) -> AsyncIterator[str]:
        yield f"{request.url.path} at {clock.now()}"

    router.sse.get("/events")(with_clock if injected else plain)
    app = compose(router, Lifecycle())
    with TestClient(app) as client:
        response = client.get("/events")
    assert response.status_code == 200
    expected = "/events at noon" if injected else "/events"
    assert f'data: "{expected}"' in response.text
    assert "event: canon.complete" in response.text
    assert "event: canon.problem" not in response.text


def test_existing_dishka_declarations_keep_working() -> None:
    lifecycle = Lifecycle()
    decorated = Router()
    explicit = Router(prefix="/explicit", route_class=DishkaRoute)

    @decorated.get("/decorated")
    @inject
    async def read_decorated(store: FromDishka[Store]) -> int:
        return store.identifier

    @explicit.get("/route")
    async def read_explicit(store: FromDishka[Store]) -> int:
        return store.identifier

    app = Application(
        features=[
            Feature(
                name="tasks",
                routers=[decorated, explicit],
                providers=[lifecycle.provider()],
            )
        ]
    ).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/decorated").json() == 1
        assert client.get("/explicit/route").json() == 2
    assert lifecycle.closed == [1, 2]


def test_injection_without_a_container_explains_the_setup() -> None:
    router = Router()

    @router.get("/store")
    async def read(store: Inject[Store]) -> int:
        return store.identifier

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client, pytest.raises(RuntimeError, match="Application"):
        client.get("/store")


def register_reader(router: Router, kind: str) -> None:
    match kind:
        case "async":

            @router.get("/{item_id}")
            async def read(
                item_id: int, store: Inject[Store], same: FromDishka[Store]
            ) -> str:
                return f"{item_id}:{store.identifier}:{store is same}"
        case "sync":

            @router.get("/{item_id}")
            def read(
                item_id: int, store: Inject[Store], same: FromDishka[Store]
            ) -> str:
                return f"{item_id}:{store.identifier}:{store is same}"
        case "sse-async":

            @router.sse.get("/{item_id}")
            async def read(
                item_id: int, store: Inject[Store], same: FromDishka[Store]
            ) -> AsyncIterator[str]:
                yield f"{item_id}:{store.identifier}:{store is same}"
        case "sse-sync":

            @router.sse.get("/{item_id}")
            def read(
                item_id: int, store: Inject[Store], same: FromDishka[Store]
            ) -> Iterator[str]:
                yield f"{item_id}:{store.identifier}:{store is same}"
        case _:
            raise ValueError(kind)


@pytest.mark.parametrize("kind", ["async", "sync", "sse-async", "sse-sync"])
@pytest.mark.parametrize(
    "unrelated", [False, True], ids=["no-container", "unrelated-graph"]
)
def test_missing_endpoint_bindings_reject_before_installation(
    kind: str, unrelated: bool
) -> None:
    events: list[str] = []

    class Other(Provider):
        @provide(scope=Scope.APP)
        def clock(self) -> Clock:
            events.append("constructed")
            return Clock()

    router = Router(prefix="/items")
    register_reader(router, kind)
    composition = Application(
        features=[
            Feature(
                name="items", routers=[router], providers=[Other()] if unrelated else []
            )
        ],
        router_factory=lambda: Router(prefix="/api"),
    )
    app = FastAPI()
    routes = tuple(app.routes)
    lifespan = app.router.lifespan_context

    [issue] = composition.check(app).issues

    assert issue.code == "canon.providers.E003"
    assert issue.feature_names == ("items",)
    assert issue.locations == (
        "GET /api/items/{item_id}",
        f"{Store.__module__}.{Store.__qualname__}",
    )
    with pytest.raises(FeatureConfigurationError, match=r"canon\.providers\.E003"):
        composition.build(app)
    assert events == []
    assert tuple(app.routes) == routes
    assert app.router.lifespan_context is lifespan
    assert app.openapi_schema is None
    assert not hasattr(app.state, "dishka_container")


@pytest.mark.parametrize(
    ("kind", "scope"),
    [
        ("async", Scope.APP),
        ("async", Scope.REQUEST),
        ("sync", Scope.APP),
        ("sync", Scope.REQUEST),
        ("sse-async", Scope.APP),
        ("sse-sync", Scope.APP),
    ],
)
def test_bound_http_and_stream_roots_preserve_schemas_and_cleanup(
    kind: str, scope: Scope
) -> None:
    events: list[str] = []

    class Services(Provider):
        @provide(scope=scope)
        async def store(self) -> AsyncIterator[Store]:
            events.append("open")
            try:
                yield Store(1)
            finally:
                events.append("close")

    router = Router(prefix="/items")
    register_reader(router, kind)
    composition = Application(
        features=[Feature(name="items", routers=[router], providers=[Services()])]
    )
    app = FastAPI()
    report = composition.check(app)
    assert report.complete and not report.has_errors
    composition.build(app)
    assert events == []
    operation = app.openapi()["paths"]["/items/{item_id}"]["get"]
    assert [item["name"] for item in operation["parameters"]] == ["item_id"]
    assert "requestBody" not in operation

    async def scenario() -> None:
        async with (
            asyncio.timeout(5),
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app), base_url="http://test", timeout=5
            ) as client,
        ):
            response = await client.get("/items/7")
            assert response.status_code == 200
            assert "7:1:True" in response.text
            assert "canon.problem" not in response.text
            if kind.startswith("sse"):
                assert "canon.complete" in response.text
            assert events == (["open", "close"] if scope is Scope.REQUEST else ["open"])

    asyncio.run(scenario())
    assert events == ["open", "close"]


@pytest.mark.parametrize("kind", ["sse-async", "sse-sync"])
def test_stream_bodies_cannot_borrow_the_closed_http_request_scope(kind: str) -> None:
    lifecycle = Lifecycle()
    router = Router()
    register_reader(router, kind)
    composition = Application(
        features=[
            Feature(name="items", routers=[router], providers=[lifecycle.provider()])
        ]
    )

    [issue] = composition.check(FastAPI()).issues

    assert issue.code == "canon.providers.E003"
    assert "APP scope" in issue.message
    assert "Inject[Scoped[T]]" in issue.hint
    assert lifecycle.opened == lifecycle.closed == []


def test_fastapi_dependencies_are_not_dishka_roots() -> None:
    calls: list[str] = []

    def value() -> int:
        calls.append("dependency")
        return 9

    router = Router()

    @router.get("/read")
    async def read(item: int = Depends(value)) -> int:
        return item

    composition = Application(features=[Feature(name="items", routers=[router])])
    app = FastAPI()
    assert not composition.check(app).has_errors
    composition.build(app)
    assert calls == []

    async def scenario() -> None:
        async with (
            asyncio.timeout(5),
            AsyncClient(
                transport=ASGITransport(app), base_url="http://test", timeout=5
            ) as client,
        ):
            assert (await client.get("/read")).json() == 9

    asyncio.run(scenario())
    assert calls == ["dependency"]


def test_predecorated_async_dishka_roots_are_checked() -> None:
    router = Router()

    @router.get("/read")
    @inject
    async def read(store: FromDishka[Store]) -> int:
        return store.identifier

    composition = Application(features=[Feature(name="items", routers=[router])])

    [issue] = composition.check(FastAPI()).issues

    assert issue.code == "canon.providers.E003"
    assert "Store" in issue.message


def test_custom_route_classes_retain_dependency_ownership() -> None:
    class CustomRoute(DishkaRoute):
        pass

    lifecycle = Lifecycle()
    router = Router(route_class=CustomRoute)

    @router.get("/read")
    async def read(store: FromDishka[Store]) -> int:
        return store.identifier

    composition = Application(
        features=[
            Feature(name="items", routers=[router], providers=[lifecycle.provider()])
        ]
    )
    app = FastAPI()
    report = composition.check(app)
    assert report.issues == ()
    assert report.complete
    composition.build(app)

    async def scenario() -> None:
        async with (
            asyncio.timeout(5),
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app), base_url="http://test", timeout=5
            ) as client,
        ):
            assert (await client.get("/read")).json() == 1

    asyncio.run(scenario())
    assert lifecycle.closed == [1]


def test_external_containers_are_not_replaced_or_resolved_by_preflight() -> None:
    lifecycle = Lifecycle()
    container = make_async_container(lifecycle.provider())
    app = FastAPI()
    setup_dishka(container, app)
    router = Router()

    @router.get("/read")
    async def read(store: Inject[Store]) -> int:
        return store.identifier

    composition = Application(features=[Feature(name="items", routers=[router])])
    report = composition.check(app)
    assert not report.has_errors
    assert any(
        check.name.startswith("providers.http:") and check.status == "skipped"
        for check in report.checks
    )
    composition.build(app)
    assert lifecycle.opened == []
    assert app.state.dishka_container is container

    async def scenario() -> None:
        try:
            async with (
                asyncio.timeout(5),
                app.router.lifespan_context(app),
                AsyncClient(
                    transport=ASGITransport(app), base_url="http://test", timeout=5
                ) as client,
            ):
                assert (await client.get("/read")).json() == 1
        finally:
            async with asyncio.timeout(5):
                await container.close()

    asyncio.run(scenario())
    assert lifecycle.closed == [1]


async def forward_authenticated_user(token: str, verifier: Inject["Verifier"]) -> str:
    return verifier.verify(token)


def sync_forward_authenticated_user(token: str, verifier: Inject["Verifier"]) -> str:
    return verifier.verify(token)


class Verifier:
    def verify(self, token: str) -> str:
        return token.upper()


class VerifierProvider(Provider):
    @provide(scope=Scope.APP)
    def verifier(self) -> Verifier:
        return Verifier()


async def authenticated_user(token: str, verifier: Inject[Verifier]) -> str:
    return verifier.verify(token)


def sync_authenticated_user(token: str, verifier: Inject[Verifier]) -> str:
    return verifier.verify(token)


@pytest.mark.parametrize(
    "dependency",
    [
        authenticated_user,
        sync_authenticated_user,
        forward_authenticated_user,
        sync_forward_authenticated_user,
    ],
)
def test_fastapi_dependencies_resolve_injected_parameters(
    dependency: object,
) -> None:
    router = Router()
    user = Annotated[str, Depends(dependency)]

    @router.get("/me")
    async def me(name: user) -> str:
        return name

    @router.get("/sync")
    def sync_me(name: user) -> str:
        return name

    app = Application(
        features=[
            Feature(name="users", routers=[router], providers=[VerifierProvider()])
        ]
    ).build(FastAPI())

    async def scenario() -> None:
        async with (
            asyncio.timeout(5),
            AsyncClient(
                transport=ASGITransport(app), base_url="http://test", timeout=5
            ) as client,
        ):
            assert (await client.get("/me", params={"token": "ada"})).json() == "ADA"
            assert (await client.get("/sync", params={"token": "bo"})).json() == "BO"

    asyncio.run(scenario())
    parameters = app.openapi()["paths"]["/me"]["get"]["parameters"]
    assert [parameter["name"] for parameter in parameters] == ["token"]


@pytest.mark.parametrize(
    ("cache", "instances"),
    [pytest.param(True, 1, id="shared"), pytest.param(False, 2, id="transient")],
)
def test_fastapi_dependencies_follow_the_provider_cache(
    *, cache: bool, instances: int
) -> None:
    class Services(Provider):
        clock = provide(Clock, scope=Scope.REQUEST, cache=cache)

    def first(clock: Inject[Clock]) -> Clock:
        return clock

    def second(clock: Inject[Clock]) -> Clock:
        return clock

    router = Router()

    @router.get("/clocks")
    async def clocks(
        one: Annotated[Clock, Depends(first)], two: Annotated[Clock, Depends(second)]
    ) -> int:
        return len({id(one), id(two)})

    app = Application(
        features=[Feature(name="clocks", routers=[router], providers=[Services()])]
    ).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/clocks").json() == instances


@pytest.mark.parametrize("dependency", [authenticated_user, forward_authenticated_user])
def test_injected_fastapi_dependencies_keep_their_override_identity(
    dependency: object,
) -> None:
    router = Router()

    @router.get("/me")
    async def me(name: Annotated[str, Depends(dependency)]) -> str:
        return name

    app = Application(
        features=[
            Feature(name="users", routers=[router], providers=[VerifierProvider()])
        ]
    ).build(FastAPI())
    app.dependency_overrides[dependency] = lambda: "override"

    with TestClient(app) as client:
        assert client.get("/me").json() == "override"


@pytest.mark.parametrize("dependency", [authenticated_user, forward_authenticated_user])
def test_missing_bindings_in_fastapi_dependencies_reject_before_installation(
    dependency: object,
) -> None:
    router = Router()

    @router.get("/me")
    async def me(name: Annotated[str, Depends(dependency)]) -> str:
        return name

    composition = Application(features=[Feature(name="users", routers=[router])])

    [issue] = composition.check(FastAPI()).issues

    assert issue.code == "canon.providers.E003"
    assert issue.locations == (
        "GET /me",
        f"{Verifier.__module__}.{Verifier.__qualname__}",
    )


def test_injected_services_are_not_reported_as_prerequisites() -> None:
    router = Router()

    @router.get("/me")
    async def me(name: Annotated[str, Depends(authenticated_user)]) -> str:
        return name

    composition = Application(
        features=[
            Feature(name="users", routers=[router], providers=[VerifierProvider()])
        ]
    )
    app = composition.build(FastAPI())

    [operation] = inspect_app(app).operations
    assert [dependency.name for dependency in operation.dependencies] == [
        f"{authenticated_user.__module__}.{authenticated_user.__qualname__}"
    ]
