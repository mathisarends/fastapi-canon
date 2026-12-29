import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import FrozenInstanceError, replace
from typing import Any, cast

import pytest
from dishka import FromDishka, Provider, Scope, provide
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.responses import Response
from starlette.types import ExceptionHandler

from fastapi_canon import (
    CanonResponse,
    Composition,
    Error,
    ErrorOptions,
    Feature,
    Router,
    WebSocket,
    public,
)
from fastapi_canon.error.registry import ErrorRegistry
from fastapi_canon.errors import FeatureConfigurationError


def test_feature_copies_inputs_and_is_frozen() -> None:
    router = APIRouter()
    routers = [router]

    feature = Feature(name="catalog", routers=routers)
    routers.clear()

    assert feature.routers == (router,)
    with pytest.raises(FrozenInstanceError):
        feature.routers = ()  # type: ignore[misc]  # Frozen value under test.


def test_feature_mounts_the_websocket_of_its_router() -> None:
    router = Router(websocket=WebSocket("/ws", requires=public))
    feature = Feature(name="tasks", routers=[router])
    assert feature.routers == (router,)
    assert [getattr(route, "path", None) for route in router.routes] == ["/ws"]


def test_feature_rejects_repeated_routers() -> None:
    router = Router(websocket=WebSocket("/ws", requires=public))
    with pytest.raises(FeatureConfigurationError, match=r"routers\[1\] duplicates"):
        Feature(name="tasks", routers=[router, router])


def test_feature_rejects_a_websocket_as_a_router() -> None:
    with pytest.raises(FeatureConfigurationError, match=r"routers\[0\].*APIRouter"):
        Feature(name="tasks", routers=[WebSocket("/ws")])  # type: ignore[list-item]  # Invalid router under test.


@pytest.mark.parametrize("name", ["", "   ", "two\nlines"])
def test_feature_requires_a_diagnostic_name(name: str) -> None:
    with pytest.raises(FeatureConfigurationError, match="feature name"):
        Feature(name=name)


@pytest.mark.parametrize(
    ("errors", "message"),
    [
        ("missing", "raises must be a sequence"),
        ([object()], "Error instance"),
        (ErrorRegistry(errors=[]), "raises must be a sequence"),
    ],
)
def test_feature_errors_accept_only_error_lists(errors: object, message: str) -> None:
    with pytest.raises(FeatureConfigurationError, match=message):
        Feature(name="items", raises=errors)  # type: ignore[arg-type]  # Verify invalid runtime declarations.


def test_feature_cannot_use_the_name_of_application_routes() -> None:
    with pytest.raises(FeatureConfigurationError, match="reserved for routes added"):
        Feature(name="<application>")


def test_composition_rejects_duplicate_feature_names() -> None:
    with pytest.raises(FeatureConfigurationError, match=r"catalog.*duplicated"):
        Composition(
            features=(
                Feature(name="catalog"),
                Feature(name="catalog"),
            )
        )


@pytest.mark.parametrize("as_tuple", [False, True])
def test_composition_accepts_feature_sequences(as_tuple: bool) -> None:
    first = Feature(name="first")
    second = Feature(name="second")
    features: Sequence[Feature] = (first, second) if as_tuple else [first, second]

    composition = Composition(features=features)

    assert composition.features == (first, second)
    assert isinstance(composition.features, tuple)


def test_composition_copies_feature_list() -> None:
    first = Feature(name="first")
    features = [first]
    composition = Composition(features=features)

    features.append(Feature(name="later"))

    assert composition.features == (first,)


def test_composition_rejects_positional_features() -> None:
    constructor = cast(Callable[..., Composition], Composition)
    with pytest.raises(TypeError, match="positional"):
        constructor(Feature(name="catalog"))


def test_composition_includes_routers_in_declaration_order() -> None:
    first = APIRouter()
    second = APIRouter()

    @first.get("/same")
    async def first_route() -> dict[str, str]:
        return {"feature": "first"}

    @second.get("/{item_id}")
    async def second_route() -> dict[str, str]:
        return {"feature": "second"}

    app = Composition(
        features=(
            Feature(name="first", routers=[first]),
            Feature(name="second", routers=[second]),
        ),
    ).build(FastAPI())

    with TestClient(app) as client:
        assert client.get("/same").json() == {"feature": "first"}
        assert client.get("/other").json() == {"feature": "second"}


def test_composition_router_factory_applies_shared_router_configuration() -> None:
    calls: list[str] = []
    created: list[APIRouter] = []

    class ApplicationRouter(APIRouter):
        pass

    async def shared_dependency() -> None:
        calls.append("dependency")

    def router_factory() -> APIRouter:
        router = ApplicationRouter(
            prefix="/api/v1",
            tags=["application"],
            dependencies=[Depends(shared_dependency)],
        )
        created.append(router)
        return router

    catalog = APIRouter(prefix="/catalog")

    @catalog.get("/items")
    async def list_items() -> list[str]:
        return []

    app = Composition(
        features=(Feature(name="catalog", routers=[catalog]),),
        router_factory=router_factory,
    ).build(FastAPI())

    with TestClient(app) as client:
        response = client.get("/api/v1/catalog/items")

    assert response.status_code == 200
    assert calls == ["dependency"]
    assert len(created) == 1
    assert isinstance(created[0], ApplicationRouter)
    assert app.openapi()["paths"]["/api/v1/catalog/items"]["get"]["tags"] == [
        "application"
    ]


def test_router_factory_must_return_a_fresh_router() -> None:
    router = APIRouter()
    router.get("/existing")(lambda: None)
    app = FastAPI()
    original_routes = tuple(app.routes)

    with pytest.raises(FeatureConfigurationError, match="fresh APIRouter"):
        Composition(
            features=(Feature(name="catalog"),),
            router_factory=lambda: router,
        ).build(app)

    assert tuple(app.routes) == original_routes


@pytest.mark.parametrize("transport", ["mcp", "ws"])
def test_router_factory_rejects_operations_outside_a_feature(transport: str) -> None:
    def root() -> Router:
        router = Router(requires=public)

        async def probe() -> str:
            return "ok"

        if transport == "mcp":
            router.mcp.tool()(probe)
        else:
            router.ws.method()(probe)
        return router

    with pytest.raises(
        FeatureConfigurationError, match=r"router_factory.*feature router"
    ):
        Composition(router_factory=root).build(FastAPI())


def test_composition_is_idempotent_for_same_declarations() -> None:
    router = APIRouter()
    feature = Feature(name="catalog", routers=[router])
    composition = Composition(features=(feature,))
    app = FastAPI()

    first = composition.build(app)
    route_count = len(app.routes)
    second = composition.build(app)

    assert first is app
    assert second is app
    assert len(app.routes) == route_count


def test_composition_rejects_a_different_second_composition() -> None:
    app = FastAPI()
    Composition(features=(Feature(name="first"),)).build(app)

    with pytest.raises(FeatureConfigurationError, match="different composition"):
        Composition(features=(Feature(name="second"),)).build(app)


def test_composition_and_error_options_are_immutable() -> None:
    feature = Feature(name="catalog")
    options = ErrorOptions(type_base="https://example.test/problems")
    composition = Composition(features=(feature,), errors=options)

    assert composition.features == (feature,)
    assert composition.errors is options
    with pytest.raises(FrozenInstanceError):
        composition.features = ()  # type: ignore[misc]  # Frozen value under test.
    with pytest.raises(FrozenInstanceError):
        options.type_base = None  # type: ignore[misc]  # Frozen value under test.


@pytest.mark.parametrize(
    ("option", "value"), [("type_base", 42), ("include_http_exceptions", 1)]
)
def test_error_options_reject_invalid_values(option: str, value: Any) -> None:
    with pytest.raises(FeatureConfigurationError, match=option):
        ErrorOptions(**{option: value})


def test_composition_rejects_shared_router_without_partial_application() -> None:
    router = APIRouter()
    app = FastAPI()
    original_routes = tuple(app.routes)

    with pytest.raises(FeatureConfigurationError, match="same router"):
        Composition(
            features=(
                Feature(name="catalog", routers=[router]),
                Feature(name="orders", routers=[router]),
            ),
        ).build(app)

    assert tuple(app.routes) == original_routes


class MissingDependency:
    pass


class InvalidProvider(Provider):
    @provide(scope=Scope.APP)
    def value(self, dependency: MissingDependency) -> str:
        return str(dependency)


def test_composition_validates_dishka_graph_without_partial_application() -> None:
    router = APIRouter()
    app = FastAPI()
    original_routes = tuple(app.routes)

    with pytest.raises(FeatureConfigurationError, match="invalid Dishka provider"):
        Composition(
            features=(
                Feature(
                    name="catalog", routers=[router], providers=[InvalidProvider()]
                ),
            ),
        ).build(app)

    assert tuple(app.routes) == original_routes


class ResourceProvider(Provider):
    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self.events = events

    @provide(scope=Scope.APP)
    async def resource(self) -> AsyncIterator[str]:
        self.events.append("provider start")
        yield "ready"
        self.events.append("provider stop")


def test_provider_class_and_factory_are_materialized_during_apply() -> None:
    created: list[str] = []

    class ClassProvider(Provider):
        def __init__(self) -> None:
            super().__init__()
            created.append("class")

    def provider_factory() -> Provider:
        created.append("factory")
        return Provider()

    feature = Feature(
        name="providers",
        providers=[ClassProvider, provider_factory],
    )

    assert created == []

    Composition(features=(feature,)).build(FastAPI())

    assert created == ["class", "factory"]


def test_invalid_provider_factory_result_names_its_feature() -> None:
    def invalid_factory() -> Provider:
        return "not a provider"  # type: ignore[return-value]  # Invalid factory result under test.

    with pytest.raises(FeatureConfigurationError, match=r"feature 'catalog'.*str"):
        Composition(
            features=(Feature(name="catalog", providers=[invalid_factory]),),
        ).build(FastAPI())


def test_composition_builds_and_closes_shared_container() -> None:
    events: list[str] = []
    router = APIRouter()

    @router.get("/resource")
    @inject
    async def resource(value: FromDishka[str]) -> dict[str, str]:
        return {"value": value}

    app = Composition(
        features=(
            Feature(
                name="resources",
                routers=[router],
                providers=[ResourceProvider(events)],
            ),
        ),
    ).build(FastAPI())

    container = app.state.dishka_container
    with TestClient(app) as client:
        assert client.get("/resource").json() == {"value": "ready"}

    assert events == ["provider start", "provider stop"]
    assert app.state.dishka_container is container


def test_lifespans_start_in_order_and_stop_in_reverse_order() -> None:
    events: list[str] = []

    @asynccontextmanager
    async def app_lifespan(app: FastAPI) -> AsyncIterator[None]:
        del app
        events.append("app start")
        yield
        events.append("app stop")

    def lifespan(name: str) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
        @asynccontextmanager
        async def manager(app: FastAPI) -> AsyncIterator[None]:
            del app
            events.append(f"{name} start")
            yield
            events.append(f"{name} stop")

        return manager

    app = FastAPI(lifespan=app_lifespan)
    Composition(
        features=(
            Feature(name="first", lifespan=lifespan("first")),
            Feature(name="second", lifespan=lifespan("second")),
        ),
    ).build(app)

    with TestClient(app):
        assert events == ["app start", "first start", "second start"]

    assert events == [
        "app start",
        "first start",
        "second start",
        "second stop",
        "first stop",
        "app stop",
    ]


def test_router_lifespans_run_inside_feature_and_dependency_lifetimes() -> None:
    events: list[str] = []

    @asynccontextmanager
    async def app_lifespan(app: FastAPI) -> AsyncIterator[None]:
        events.append("app-start")
        yield
        events.append("app-stop")

    @asynccontextmanager
    async def feature_lifespan(app: FastAPI) -> AsyncIterator[None]:
        events.append("feature-start")
        yield
        events.append("feature-stop")

    @asynccontextmanager
    async def router_lifespan(app: FastAPI) -> AsyncIterator[None]:
        events.append("router-start")
        assert await app.state.dishka_container.get(str) == "available"
        yield
        assert await app.state.dishka_container.get(str) == "available"
        events.append("router-stop")

    class Resources(Provider):
        @provide(scope=Scope.APP)
        async def resource(self) -> AsyncIterator[str]:
            events.append("resource-open")
            yield "available"
            events.append("resource-close")

    app = Composition(
        features=(
            Feature(
                name="rtc",
                routers=[APIRouter(lifespan=router_lifespan)],
                providers=[Resources],
                lifespan=feature_lifespan,
            ),
        )
    ).build(FastAPI(lifespan=app_lifespan))
    with TestClient(app):
        pass
    assert events == [
        "app-start",
        "feature-start",
        "router-start",
        "resource-open",
        "router-stop",
        "feature-stop",
        "app-stop",
        "resource-close",
    ]


@pytest.mark.parametrize("app_lifespan", [False, True])
def test_router_event_handlers_run_once(app_lifespan: bool) -> None:
    events: list[str] = []
    app_events: list[str] = []

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app_events.append("startup")
        yield
        app_events.append("shutdown")

    class Resources(Provider):
        @provide(scope=Scope.APP)
        def resource(self) -> str:
            return "available"

    router = APIRouter(
        on_startup=[lambda: events.append("startup")],
        on_shutdown=[lambda: events.append("shutdown")],
    )
    app = (
        FastAPI(lifespan=lifespan)
        if app_lifespan
        else FastAPI(
            on_startup=[lambda: app_events.append("startup")],
            on_shutdown=[lambda: app_events.append("shutdown")],
        )
    )
    Composition(
        features=(Feature(name="legacy", routers=[router], providers=[Resources]),)
    ).build(app)
    with TestClient(app):
        pass
    assert events == ["startup", "shutdown"]
    assert app_events == ["startup", "shutdown"]


def test_lifespan_cleans_up_when_later_startup_fails() -> None:
    events: list[str] = []

    @asynccontextmanager
    async def started(app: FastAPI) -> AsyncIterator[None]:
        del app
        events.append("start")
        try:
            yield
        finally:
            events.append("stop")

    @asynccontextmanager
    async def failing(app: FastAPI) -> AsyncIterator[None]:
        if app.state.fail_startup:
            raise RuntimeError("startup failed")
        yield

    app = FastAPI()
    app.state.fail_startup = True
    Composition(
        features=(
            Feature(name="started", lifespan=started),
            Feature(name="failing", lifespan=failing),
        ),
    ).build(app)

    async def startup() -> None:
        async with asyncio.timeout(5), app.router.lifespan_context(app):
            pytest.fail("the failing feature must prevent startup")

    with pytest.raises(RuntimeError, match="startup failed"):
        asyncio.run(startup())

    assert events == ["start", "stop"]


class NotFoundError(Exception):
    pass


def test_error_registries_are_merged_for_runtime_and_openapi() -> None:
    error = Error(
        error=NotFoundError,
        status=404,
        code="item_not_found",
        title="Item not found",
    )
    errors = ErrorRegistry(name="items", errors=[error])
    router = APIRouter()

    @router.get("/items/{item_id}", responses=errors.responses(error))
    async def get_item(item_id: str) -> None:
        del item_id
        raise NotFoundError

    app = Composition(
        features=(Feature(name="items", routers=[router], raises=[error]),),
        errors=ErrorOptions(type_base="https://example.test/problems"),
    ).build(FastAPI())

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/items/missing")

    assert response.status_code == 404
    assert response.json()["type"] == ("https://example.test/problems/item_not_found")
    assert (
        app.openapi()["paths"]["/items/{item_id}"]["get"]["responses"]["404"]
        is not None
    )


def test_feature_collects_declared_errors_from_canon_router() -> None:
    error = Error(
        error=NotFoundError,
        status=404,
        code="item_not_found",
        title="Item not found",
    )
    router = Router(requires=public)

    @router.get("/items/{item_id}", raises=[error])
    async def get_item(item_id: str) -> None:
        del item_id
        raise NotFoundError

    feature = Feature(name="items", routers=[router])
    app = Composition(
        features=(feature,),
        errors=ErrorOptions(type_base="https://example.test/problems"),
    ).build(FastAPI())

    assert tuple(feature.error_registry or ()) == (error,)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/items/missing")
    assert response.status_code == 404
    assert response.json()["code"] == "item_not_found"


def test_replace_keeps_explicit_errors_and_follows_replaced_routers() -> None:
    class RouterDeclaredError(Exception):
        pass

    listed = Error(error=NotFoundError, status=404, code="item_not_found")
    declared = Error(error=RouterDeclaredError, status=409, code="item_conflict")
    router = Router(requires=public)
    router.get("/items", operation_id="items.list", raises=[declared])(lambda: None)
    feature = Feature(name="items", routers=[router], raises=[listed])

    without_providers = replace(feature, providers=())
    without_routers = replace(feature, routers=())

    assert without_providers == feature
    assert set(without_providers.error_registry or ()) == {listed, declared}
    assert without_routers.raises == (listed,)
    assert tuple(without_routers.error_registry or ()) == (listed,)


def test_replace_changes_composition_field_and_keeps_overrides() -> None:
    feature = Feature(name="items")
    override = Provider()
    composition = Composition(features=[feature]).override(override)

    changed = replace(composition, request_logging=True)

    assert changed.request_logging is True
    assert changed.features == (feature,)
    assert changed.overrides == (override,)
    assert composition.request_logging is False


def test_shared_error_definition_is_registered_once_across_features() -> None:
    error = Error(
        error=NotFoundError,
        status=404,
        code="item_not_found",
        title="Item not found",
    )
    first = Router(requires=public)
    second = Router(requires=public)
    first.get("/first", operation_id="first.get", raises=[error])(lambda: None)
    second.get("/second", operation_id="second.get", raises=[error])(lambda: None)

    app = Composition(
        features=(
            Feature(name="first", routers=[first]),
            Feature(name="second", routers=[second]),
        ),
        errors=ErrorOptions(type_base="https://example.test/problems"),
    ).build(FastAPI())

    assert "404" in app.openapi()["paths"]["/first"]["get"]["responses"]
    assert "404" in app.openapi()["paths"]["/second"]["get"]["responses"]


def test_composition_installs_success_openapi_without_an_error_registry() -> None:
    router = APIRouter()
    router.get(
        "/ready",
        status_code=307,
        responses=CanonResponse.empty(status=307).responses(),
    )(lambda: None)
    app = Composition(features=(Feature(name="health", routers=[router]),)).build(
        FastAPI()
    )

    schema = app.openapi()

    responses = schema["paths"]["/ready"]["get"]["responses"]
    assert responses["307"] == {"description": "No content"}
    assert "500" in responses
    assert "x-fastapi-canon" not in str(schema)


def test_error_collision_does_not_install_routers() -> None:
    class OtherNotFoundError(Exception):
        pass

    first = Error(
        error=NotFoundError,
        status=404,
        code="same_code",
        title="First",
    )
    second = Error(
        error=OtherNotFoundError,
        status=404,
        code="same_code",
        title="Second",
    )
    router = APIRouter()
    app = FastAPI()
    original_routes = tuple(app.routes)

    with pytest.raises(FeatureConfigurationError, match="conflicting code"):
        Composition(
            features=(
                Feature(
                    name="first",
                    routers=[router],
                    raises=[first],
                ),
                Feature(
                    name="second",
                    raises=[second],
                ),
            ),
            errors=ErrorOptions(type_base="https://example.test/problems"),
        ).build(app)

    assert tuple(app.routes) == original_routes


def test_feature_exception_handler_is_installed() -> None:
    class TeapotError(Exception):
        pass

    async def handler(request: Request, exception: Exception) -> Response:
        del request, exception
        return JSONResponse({"handled": True}, status_code=418)

    router = APIRouter()

    @router.get("/teapot")
    async def teapot() -> None:
        raise TeapotError

    app = Composition(
        features=(
            Feature(
                name="teapot",
                routers=[router],
                exception_handlers={TeapotError: handler},
            ),
        ),
    ).build(FastAPI())

    with TestClient(app) as client:
        response = client.get("/teapot")

    assert response.status_code == 418
    assert response.json() == {"handled": True}


@pytest.mark.parametrize(
    ("handlers", "message"),
    [
        ([object()], "must be a mapping"),
        ({"Teapot": print}, "keys must be Exception subclasses"),
        ({ValueError: "handler"}, "ValueError must be callable"),
    ],
)
def test_feature_rejects_invalid_exception_handlers(
    handlers: object, message: str
) -> None:
    with pytest.raises(FeatureConfigurationError, match=message):
        Feature(name="teapot", exception_handlers=handlers)  # type: ignore[arg-type]  # Invalid input is the subject.


def test_feature_exception_handlers_are_read_only() -> None:
    async def handler(request: Request, exception: Exception) -> Response:
        del request, exception
        return Response(status_code=400)

    handlers: dict[type[Exception], ExceptionHandler] = {ValueError: handler}
    feature = Feature(name="teapot", exception_handlers=handlers)
    handlers.clear()

    assert dict(feature.exception_handlers) == {ValueError: handler}
    with pytest.raises(TypeError):
        feature.exception_handlers[KeyError] = handler  # type: ignore[index]  # Mutation is the subject.


def test_feature_with_exception_handlers_stays_hashable() -> None:
    async def handler(request: Request, exception: Exception) -> Response:
        del request, exception
        return Response(status_code=400)

    first = Feature(name="teapot", exception_handlers={ValueError: handler})
    second = Feature(name="teapot", exception_handlers={ValueError: handler})

    assert first == second
    assert hash(first) == hash(second)


def test_router_factory_rejects_an_owned_websocket_without_operations() -> None:
    app = FastAPI()
    routes = tuple(app.routes)
    composition = Composition(
        router_factory=lambda: Router(
            websocket=WebSocket("/discarded", requires=public)
        ),
    )
    with pytest.raises(
        FeatureConfigurationError, match=r"router_factory.*[Ww]eb[Ss]ocket"
    ):
        composition.build(app)
    assert tuple(app.routes) == routes
