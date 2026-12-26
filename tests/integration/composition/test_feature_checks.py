import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import wraps
from inspect import Signature
from typing import Annotated, Any

import pytest
from dishka import FromDishka, Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import inject, setup_dishka
from fastapi import APIRouter, Depends, FastAPI, WebSocket as FastAPIWebSocket
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, ConfigDict

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Inject,
    Router,
    WebSocket,
    check_app,
    gate,
)
from fastapi_canon.diagnostics import (
    CheckContext,
    CheckIssue,
    CheckReport,
    CheckResult,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import (
    CheckLog,
    Installer,
    Integration,
    IntegrationContext,
    RouteContext,
    attached_route,
)
from fastapi_canon.integrations import Logging, RequestLogging
from fastapi_canon.websockets import (
    BinaryInput,
    BinaryOutput,
    Connection,
    TextSocket,
)


class MissingService:
    pass


class BrokenProvider(Provider):
    @provide(scope=Scope.APP)
    def service(self, missing: MissingService) -> str:
        return str(missing)


class LazyProvider(Provider):
    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self.events = events

    @provide(scope=Scope.APP)
    async def resource(self) -> AsyncIterator[str]:
        self.events.append("resource.start")
        yield "ready"
        self.events.append("resource.stop")


def test_build_compiles_the_final_document_once() -> None:
    compiled: list[str] = []

    def record_schema(schema: dict[str, Any]) -> None:
        compiled.append(schema["title"])

    class Item(BaseModel):
        model_config = ConfigDict(json_schema_extra=record_schema)

        name: str

    app = FastAPI(title="Inventory", version="2", servers=[{"url": "/edge"}])
    app.get("/health")(lambda: "ready")
    app.webhooks.post("created")(lambda: None)
    router = Router()
    router.get("/items", response_model=list[Item])(list)
    composition = Composition(features=[Feature(name="items", routers=[router])])
    document = composition.build(app).openapi()
    assert compiled == ["Item"]
    assert document["info"] == {"title": "Inventory", "version": "2"}
    assert document["servers"] == [{"url": "/edge"}]
    assert set(document["paths"]) == {"/health", "/items"}
    assert "created" in document["webhooks"]
    app.openapi_schema = None
    assert app.openapi() == document


def test_installer_routes_are_in_the_final_document() -> None:
    class Status(Integration):
        def prepare(self, context: IntegrationContext) -> Installer:
            def install(app: FastAPI, container: object) -> None:
                app.get("/status")(lambda: "ready")

            return Installer(install)

    app = Composition(integrations=[Status()]).build(FastAPI())
    assert "/status" in app.openapi()["paths"]


def test_changed_operation_id_uses_the_installed_routes() -> None:
    ids: list[str] = []

    def generate(route: APIRoute) -> str:
        ids.append(f"{route.name}_{len(ids)}")
        return ids[-1]

    app = FastAPI(generate_unique_id_function=generate)
    router = APIRouter()
    router.get("/items")(list)
    Composition(features=[Feature(name="items", routers=[router])]).build(app)
    assert app.openapi()["paths"]["/items"]["get"]["operationId"] == ids[-1]


def test_check_collects_independent_failures_without_installing() -> None:
    shared = APIRouter()
    app = FastAPI()
    routes = tuple(app.routes)
    handlers = dict(app.exception_handlers)
    lifespan = app.router.lifespan_context
    composition = Composition(
        features=(
            Feature(name="projects", routers=[shared], providers=[BrokenProvider]),
            Feature(name="archive", routers=[shared]),
        )
    )

    report = composition.check(app)

    assert {issue.code for issue in report.issues} == {
        "canon.routing.E001",
        "canon.providers.E001",
    }
    assert report.has_errors
    assert not report.complete
    provider_issue = next(
        issue for issue in report.issues if issue.code == "canon.providers.E001"
    )
    assert provider_issue.feature_names == ("projects",)
    assert provider_issue.locations == (
        f"{BrokenProvider.__module__}.{BrokenProvider.__qualname__}",
    )
    assert ("contracts.http", "skipped") in {
        (check.name, check.status) for check in report.checks
    }
    assert tuple(app.routes) == routes
    assert app.exception_handlers == handlers
    assert app.router.lifespan_context is lifespan
    assert app.openapi_schema is None
    assert not hasattr(app.state, "dishka_container")
    with pytest.raises(FeatureConfigurationError, match="same router"):
        composition.build(app)
    assert tuple(app.routes) == routes


def test_check_materializes_factories_without_starting_resources() -> None:
    events: list[str] = []

    def provider_factory() -> Provider:
        events.append("factory")
        return LazyProvider(events)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        events.append("lifespan.start")
        yield
        events.append("lifespan.stop")

    composition = Composition(
        features=(
            Feature(name="projects", providers=[provider_factory], lifespan=lifespan),
        )
    )
    app = FastAPI()

    report = composition.check(app)
    assert report.complete and not report.has_errors
    assert events == ["factory"]

    composition.build(app)
    assert events == ["factory", "factory"]
    assert composition.check(app).complete
    assert events == ["factory", "factory"]

    async def run_lifespan() -> None:
        async with asyncio.timeout(5), app.router.lifespan_context(app):
            assert events == ["factory", "factory", "lifespan.start"]

    asyncio.run(run_lifespan())
    assert events == ["factory", "factory", "lifespan.start", "lifespan.stop"]


def test_duplicate_operation_ids_name_both_features_and_routes() -> None:
    first = APIRouter()
    second = APIRouter()
    first.get("/projects", operation_id="projects.get")(lambda: "projects")
    second.get("/archive", operation_id="projects.get")(lambda: "archive")
    composition = Composition(
        features=(
            Feature(name="projects", routers=[first]),
            Feature(name="archive", routers=[second]),
        )
    )
    app = FastAPI()

    report = composition.check(app)

    assert report.has_errors
    (issue,) = report.issues
    assert issue.code == "canon.routing.E002"
    assert issue.feature_names == ("projects", "archive")
    assert issue.locations == ("GET /projects", "GET /archive")
    assert "operation_id" in issue.hint
    with pytest.raises(FeatureConfigurationError, match="Duplicate operation ID"):
        composition.build(app)
    assert not hasattr(app.state, "dishka_container")


def test_feature_checks_receive_detached_context_and_run_during_validation() -> None:
    calls: list[str] = []

    def check_exports(context: CheckContext) -> list[CheckIssue]:
        calls.append(context.feature.name)
        assert context.composition.features == (context.feature,)
        return [
            CheckIssue(
                "reports.W001",
                "No export operation configured",
                "Add an export operation.",
                severity="warning",
            )
        ]

    checks = [check_exports]
    feature = Feature(name="reports", checks=checks)
    checks.clear()
    composition = Composition(features=(feature,))
    app = FastAPI()

    report = composition.check(app)
    assert report.complete and not report.has_errors
    assert report.issues[0].feature_names == ("reports",)
    composition.build(app)
    assert calls == ["reports", "reports"]
    composition.build(app)
    assert calls == ["reports", "reports", "reports"]


def test_broken_feature_check_is_incomplete_and_blocks_installation() -> None:
    def broken(context: CheckContext) -> list[CheckIssue]:
        raise RuntimeError("secret must not appear in diagnostics")

    composition = Composition(features=(Feature(name="reports", checks=[broken]),))
    app = FastAPI()
    report = composition.check(app)

    assert report.has_errors and not report.complete
    assert report.issues[0].code == "canon.checks.E001"
    assert report.checks[-1].status == "incomplete"
    assert report.checks[-1].name.startswith("checks.feature:")
    assert "(RuntimeError)" in report.issues[0].message
    assert "secret" not in report.issues[0].message
    with pytest.raises(FeatureConfigurationError, match="did not complete"):
        composition.build(app)


def test_check_on_another_installed_composition_reports_conflict() -> None:
    app = Composition(features=(Feature(name="first"),)).build(FastAPI())
    report = Composition(features=(Feature(name="second"),)).check(app)
    assert report.has_errors
    assert report.issues[0].code == "canon.composition.E001"
    assert report.checks[0].status == "failed"
    assert report.checks[0].name == "composition.installation"


def test_check_includes_existing_application_operation_ids() -> None:
    app = FastAPI()
    app.get("/existing", operation_id="projects.get")(lambda: "existing")
    router = APIRouter()
    router.get("/projects", operation_id="projects.get")(lambda: "projects")
    composition = Composition(features=(Feature(name="projects", routers=[router]),))
    report = composition.check(app)
    (issue,) = report.issues
    assert issue.code == "canon.routing.E002"
    assert issue.feature_names == ("<application>", "projects")
    assert issue.locations == ("GET /existing", "GET /projects")


def test_async_feature_checks_are_rejected_before_they_create_coroutines() -> None:
    async def check(context: CheckContext) -> list[CheckIssue]:
        return []

    with pytest.raises(FeatureConfigurationError, match="synchronous"):
        Feature(name="reports", checks=[check])  # type: ignore[list-item]  # Verify invalid runtime input.


def test_check_detects_operation_ids_added_after_installation() -> None:
    router = APIRouter()
    router.get("/projects", operation_id="projects.get")(lambda: "projects")
    composition = Composition(features=(Feature(name="projects", routers=[router]),))
    app = composition.build(FastAPI())
    schema = app.openapi_schema
    app.get("/later", operation_id="projects.get")(lambda: "later")
    report = composition.check(app)
    assert report.has_errors and not report.complete
    assert report.issues[0].code == "canon.routing.E002"
    assert report.issues[0].locations == ("GET /projects", "GET /later")
    assert app.openapi_schema is schema
    with pytest.raises(FeatureConfigurationError, match="Duplicate operation ID"):
        composition.build(app)


@pytest.mark.parametrize(
    ("first_path", "second_path"),
    [
        ("/same", "/same"),
        ("/items/{item_id}", "/items/{other_id}"),
        ("/items/{item_id:str}", "/items/{other_id}"),
        ("/items/{item_id:int}", "/items/{other_id:int}"),
    ],
    ids=["literal", "parameters", "default-converter", "typed-converter"],
)
@pytest.mark.parametrize("existing", [False, True], ids=["features", "application"])
def test_http_path_collisions_reject_before_installation(
    first_path: str, second_path: str, existing: bool
) -> None:
    first = APIRouter(prefix="/v1")
    second = APIRouter()
    first.get(first_path, operation_id="first", include_in_schema=False)(lambda: "one")
    second.get(second_path, operation_id="second")(lambda: "two")
    nested = APIRouter(prefix="/v1")
    nested.include_router(second)
    app = FastAPI()
    features = [Feature(name="two", routers=[nested])]
    if existing:
        app.include_router(first)
    else:
        features.insert(0, Feature(name="one", routers=[first]))
    composition = Composition(features=features)
    routes = tuple(app.routes)
    handlers = dict(app.exception_handlers)
    lifespan = app.router.lifespan_context

    report = composition.check(app)

    [issue] = report.issues
    assert issue.code == "canon.routing.E003"
    assert issue.feature_names == ("<application>" if existing else "one", "two")
    assert issue.locations == (
        "GET /v1" + first_path.replace(":str", "").replace(":int", ""),
        "GET /v1" + second_path.replace(":int", ""),
    )
    assert report.has_errors
    assert ("routing.paths", "failed") in {
        (check.name, check.status) for check in report.checks
    }
    with pytest.raises(FeatureConfigurationError, match="Ambiguous HTTP route"):
        composition.build(app)
    assert tuple(app.routes) == routes
    assert app.exception_handlers == handlers
    assert app.router.lifespan_context is lifespan
    assert app.openapi_schema is None
    assert not hasattr(app.state, "dishka_container")


def test_distinct_http_routes_remain_reachable() -> None:
    router = APIRouter(prefix="/items")
    router.get("/fixed", operation_id="fixed")(lambda: "fixed")
    router.get("/{item_id:int}", operation_id="integer")(lambda: "integer")
    router.get("/{other_id}", operation_id="string")(lambda: "string")
    router.post("/fixed", operation_id="create")(lambda: "created")
    other = APIRouter(prefix="/other")
    other.get("/fixed", operation_id="other")(lambda: "other")
    composition = Composition(
        features=[Feature(name="items", routers=[router, other])],
        router_factory=lambda: APIRouter(prefix="/api"),
    )
    app = composition.build(FastAPI())

    async def exercise() -> None:
        async with (
            asyncio.timeout(5),
            AsyncClient(
                transport=ASGITransport(app), base_url="http://test", timeout=5
            ) as client,
        ):
            assert (await client.get("/api/items/fixed")).json() == "fixed"
            assert (await client.get("/api/items/42")).json() == "integer"
            assert (await client.get("/api/items/name")).json() == "string"
            assert (await client.post("/api/items/fixed")).json() == "created"
            assert (await client.get("/api/other/fixed")).json() == "other"

    asyncio.run(exercise())
    assert not composition.check(app).has_errors


def test_http_path_check_includes_composition_router_prefix() -> None:
    router = APIRouter()
    router.get("/same", operation_id="feature")(lambda: "feature")
    composition = Composition(
        features=[Feature(name="feature", routers=[router])],
        router_factory=lambda: APIRouter(prefix="/api"),
    )
    app = FastAPI()
    app.get("/api/same", operation_id="existing")(lambda: "existing")

    [issue] = composition.check(app).issues

    assert issue.code == "canon.routing.E003"
    assert issue.locations == ("GET /api/same", "GET /api/same")


def test_http_path_check_runs_after_installation() -> None:
    router = APIRouter()
    router.get("/same", operation_id="first")(lambda: "first")
    composition = Composition(features=[Feature(name="first", routers=[router])])
    app = composition.build(FastAPI())
    schema = app.openapi_schema
    app.get("/same", operation_id="later", include_in_schema=False)(lambda: "later")

    [issue] = composition.check(app).issues

    assert issue.code == "canon.routing.E003"
    assert issue.feature_names == ("first", "<application>")
    assert app.openapi_schema is schema
    with pytest.raises(FeatureConfigurationError, match="Ambiguous HTTP route"):
        composition.build(app)


@pytest.mark.parametrize("existing", [False, True], ids=["features", "application"])
@pytest.mark.parametrize("shared_prefix", ["", "/api"], ids=["direct", "factory"])
@pytest.mark.parametrize(
    ("native", "first_path", "second_path"),
    [
        (False, "/ws", "/ws"),
        (False, "/{item_id}/ws", "/{other_id}/ws"),
        (True, "/ws", "/ws"),
        (True, "/{item_id}/ws", "/{other_id}/ws"),
        (True, "/{item_id:str}/ws", "/{other_id}/ws"),
    ],
    ids=[
        "websocket-literal",
        "websocket-parameters",
        "native-literal",
        "native-parameters",
        "native-default-converter",
    ],
)
def test_websocket_paths_are_checked_across_composition_boundaries(
    native: bool,
    existing: bool,
    shared_prefix: str,
    first_path: str,
    second_path: str,
) -> None:
    first = Router(
        prefix=shared_prefix + "/v1" if existing else "/v1",
        websocket=None if native or existing else WebSocket(first_path, name="first"),
    )
    if native:

        @first.websocket(first_path, name="first")
        async def raw(websocket: FastAPIWebSocket) -> None:
            await websocket.accept()
    elif existing:

        @first.socket(first_path, name="first")
        async def messages(message: str) -> str:
            return message

    second = Router(websocket=WebSocket(second_path, name="second"))
    parent = Router(prefix="/v1")
    parent.include_router(second)
    app = FastAPI()
    features = [Feature(name="two", routers=[parent])]
    if existing:
        app.include_router(first)
    else:
        features.insert(0, Feature(name="one", routers=[first]))
    factory_calls: list[str] = []

    def router_factory() -> Router:
        factory_calls.append("router")
        return Router(prefix=shared_prefix)

    composition = Composition(
        features=features, router_factory=router_factory if shared_prefix else None
    )
    routes = tuple(app.routes)
    handlers = dict(app.exception_handlers)
    lifespan = app.router.lifespan_context

    [issue] = composition.check(app).issues

    assert issue.code == "canon.routing.E004"
    assert issue.feature_names == ("<application>" if existing else "one", "two")
    assert issue.locations == (
        f"WEBSOCKET {shared_prefix}/v1{first_path.replace(':str', '')} (first)",
        f"WEBSOCKET {shared_prefix}/v1{second_path} (second)",
    )
    assert factory_calls == (["router"] if shared_prefix else [])
    with pytest.raises(FeatureConfigurationError, match="Duplicate WebSocket path"):
        composition.build(app)
    assert tuple(app.routes) == routes
    assert app.exception_handlers == handlers
    assert app.router.lifespan_context is lifespan
    assert app.openapi_schema is None
    assert not hasattr(app.state, "dishka_container")


@pytest.mark.parametrize(
    "unrelated_provider", [False, True], ids=["no-container", "unrelated-graph"]
)
def test_missing_websocket_method_bindings_fail_without_starting_resources(
    unrelated_provider: bool,
) -> None:
    events: list[str] = []
    stores = Router(namespace="stores", websocket=WebSocket("/v1/ws"))

    @stores.ws.method(name="read")
    async def read(store: Inject[MissingService]) -> str:
        return "unreachable"

    composition = Composition(
        features=[
            Feature(
                name="stores",
                routers=[stores],
                providers=[LazyProvider(events)] if unrelated_provider else [],
            )
        ],
        router_factory=lambda: Router(prefix="/api"),
    )
    app = FastAPI()
    routes = tuple(app.routes)
    lifespan = app.router.lifespan_context

    [issue] = composition.check(app).issues

    assert issue.code == "canon.providers.E002"
    assert issue.feature_names == ("stores",)
    service = f"{MissingService.__module__}.{MissingService.__qualname__}"
    assert issue.locations == ("WEBSOCKET /api/v1/ws (stores.read)", service)
    assert service in issue.message
    with pytest.raises(FeatureConfigurationError, match=r"canon\.providers\.E002"):
        composition.build(app)
    assert events == []
    assert tuple(app.routes) == routes
    assert app.router.lifespan_context is lifespan
    assert app.openapi_schema is None
    assert not hasattr(app.state, "dishka_container")


def test_websocket_preflight_does_not_freeze_caller_owned_routers() -> None:
    router = Router()

    @router.ws.method(name="first")
    async def first() -> str:
        return "ready"

    def check() -> CheckReport:
        feature = Feature(name="stores", routers=[router])
        return Composition(features=[feature]).check(FastAPI())

    assert not check().has_errors

    @router.ws.method(name="later")
    async def later(store: Inject[MissingService]) -> str:
        return "unreachable"

    [issue] = check().issues

    assert issue.code == "canon.providers.E002"
    assert issue.locations[0] == "WEBSOCKET /ws (later)"


def test_gate_dependencies_do_not_supply_method_dependencies() -> None:
    class Session:
        pass

    async def open_service() -> MissingService:
        return MissingService()

    @gate()
    async def open_session(
        service: Annotated[MissingService, Depends(open_service)],
    ) -> Session:
        return Session()

    router = Router(websocket=WebSocket("/ws", requires=open_session))

    @router.ws.method(name="read")
    async def read(store: Inject[MissingService]) -> str:
        return "unreachable"

    composition = Composition(features=[Feature(name="stores", routers=[router])])

    [issue] = composition.check(FastAPI()).issues

    assert issue.code == "canon.providers.E002"
    assert "MissingService" in issue.message


@pytest.mark.parametrize("scope", [Scope.ACTION, Scope.STEP])
def test_websocket_preflight_rejects_bindings_below_the_call_scope(
    scope: Scope,
) -> None:
    created: list[MissingService] = []

    class TooDeep(Provider):
        @provide(scope=scope)
        def missing(self) -> MissingService:
            value = MissingService()
            created.append(value)
            return value

    router = Router()

    @router.ws.method(name="read")
    async def read(store: Inject[MissingService]) -> str:
        return "unreachable"

    composition = Composition(
        features=[Feature(name="stores", routers=[router], providers=[TooDeep()])]
    )

    [issue] = composition.check(FastAPI()).issues

    assert issue.code == "canon.providers.E002"
    assert created == []


def test_built_app_reports_exclude_success_entries_that_match_no_route() -> None:
    router = Router(prefix="/tasks", websocket=WebSocket("/ws"))
    router.get("/{task_id}")(lambda task_id: task_id)
    composition = Composition(
        prefix="/api/v1",
        features=[Feature(name="tasks", routers=[router])],
        service="tasks",
        logging=Logging(
            requests=RequestLogging(
                exclude_success=[
                    "/api/v1/tasks/{task_id}",
                    "/api/v1/tasks/ws",
                    "/probes/live",
                    "/tasks/ws",
                ]
            )
        ),
    )
    app = FastAPI()
    app.mount("/probes", FastAPI())
    (issue,) = composition.check(composition.build(app)).issues
    assert (issue.code, issue.severity) == ("canon.logging.W001", "warning")
    assert issue.locations == ("/tasks/ws",)


def test_installed_check_keeps_build_results_and_covers_later_routes() -> None:
    router = Router(prefix="/projects")
    pages = Router(prefix="/pages")

    @router.socket("/messages", name="messages")
    async def messages(message: str) -> str:
        return message

    @pages.get("/{page}")
    async def page(page: str, service: Inject[MissingService]) -> str:
        return page

    composition = Composition(features=[Feature(name="projects", routers=[router])])
    preflight = composition.check(FastAPI())
    app = composition.build(FastAPI())
    installed = check_app(app)
    app.include_router(pages)
    extended = check_app(app)

    socket = "providers.websocket:projects:/projects/messages:messages"
    assert {check.name: check.status for check in installed.checks} == {
        check.name: check.status for check in preflight.checks
    }
    assert (installed.complete, installed.has_errors) == (True, False)
    assert {check.name: check.status for check in installed.checks}[socket] == "passed"
    [issue] = extended.issues
    assert issue.code == "canon.providers.E003"
    assert issue.locations[0] == "GET /pages/{page}"
    assert composition.check(app) == extended


class GateValue:
    pass


@gate()
async def supplies_value() -> GateValue:
    return GateValue()


def installed_app(*routers: Router) -> FastAPI:
    router = Router(prefix="/projects")
    router.get("")(lambda: None)
    feature = Feature(name="projects", routers=[router], providers=[LazyProvider([])])
    app = Composition(features=[feature]).build(FastAPI())
    for later in Feature(name="later", routers=routers).routers:
        app.include_router(later)
    return app


def test_later_websocket_method_with_an_unbound_service_is_reported() -> None:
    router = Router(prefix="/late", namespace="late", websocket=WebSocket("/ws"))

    @router.ws.method()
    async def read(service: Inject[MissingService]) -> str:
        return "unreachable"

    [issue] = check_app(installed_app(router)).issues

    assert issue.code == "canon.providers.E002"
    assert issue.locations[0] == "WEBSOCKET /late/ws (late.read)"


def test_later_websocket_method_may_inject_a_value_of_its_gate() -> None:
    router = Router(
        prefix="/late",
        namespace="late",
        requires=supplies_value,
        websocket=WebSocket("/ws"),
    )

    @router.ws.method()
    async def read(value: Inject[GateValue], text: Inject[str]) -> str:
        return text

    report = check_app(installed_app(router))

    assert report.issues == ()
    assert report.complete


def test_later_socket_with_an_unbound_service_is_reported() -> None:
    router = Router(prefix="/late")

    @router.socket("/messages")
    async def messages(message: str, service: Inject[MissingService]) -> str:
        return message

    [issue] = check_app(installed_app(router)).issues

    assert issue.code == "canon.providers.E002"
    assert issue.locations[0] == "WEBSOCKET /late/messages (messages)"


@gate()
async def needs_missing_service(service: Inject[MissingService]) -> bool:
    return True


def websocket_report(router: Router) -> CheckReport:
    feature = Feature(name="live", routers=[router], providers=[LazyProvider([])])
    return Composition(features=[feature]).check(FastAPI())


def test_sockets_and_binary_streams_may_inject_what_their_connection_supplies() -> None:
    router = Router(prefix="/rooms/{room}", namespace="live", requires=supplies_value)

    @router.socket("/feed")
    async def feed(
        room: int,
        socket: Inject[TextSocket],
        connection: Inject[Connection],
        value: Inject[GateValue],
        text: Inject[str],
    ) -> None:
        await socket.send(text)

    @router.socket("/echo")
    async def echo(message: str, room: int, text: Inject[str]) -> str:
        return message

    @router.stream("/frames")
    async def frames(room: int, text: Inject[str]) -> AsyncIterator[bytes]:
        yield text.encode()

    @router.stream("/copy")
    async def copy(
        room: int, source: Inject[BinaryInput], output: Inject[BinaryOutput]
    ) -> None:
        async for frame in source:
            await output.send(frame)

    report = websocket_report(router)

    assert report.issues == ()
    assert report.complete
    names = [check.name.rpartition(":")[2] for check in report.checks]
    assert {"live.feed", "live.echo", "live.frames", "live.copy"} <= set(names)


def scoped_provider() -> Provider:
    provider = Provider(scope=Scope.REQUEST)
    provider.provide(MissingService)
    provider.provide(GateValue, scope=Scope.SESSION)
    return provider


@pytest.mark.parametrize("kind", ["inject", "dishka", "dependency"])
def test_native_websocket_route_accepts_session_but_not_request_services(
    kind: str,
) -> None:
    async def nested(service: Inject[MissingService]) -> None:
        return None

    async def injected(
        socket: FastAPIWebSocket,
        value: Inject[GateValue],
        service: Inject[MissingService],
    ) -> None:
        await socket.close()

    @inject
    async def dishka(
        socket: FastAPIWebSocket, service: FromDishka[MissingService]
    ) -> None:
        await socket.close()

    async def dependent(
        socket: FastAPIWebSocket, _: Annotated[None, Depends(nested)]
    ) -> None:
        await socket.close()

    endpoints = {"inject": injected, "dishka": dishka, "dependency": dependent}
    router = APIRouter()
    router.websocket("/raw", name="raw")(endpoints[kind])
    live = Feature(name="live", routers=[router], providers=[scoped_provider()])
    report = Composition(features=[live]).check(FastAPI())
    app = Composition(
        features=[Feature(name="live", routers=[Router()], providers=live.providers)]
    ).build(FastAPI())
    app.include_router(router)

    for owner, result in (("live", report), ("<application>", check_app(app))):
        [issue] = result.issues
        assert issue.code == "canon.providers.E002"
        assert issue.feature_names == (owner,)
        assert issue.locations[0] == "WEBSOCKET /raw (raw)"
        assert issue.locations[1].endswith("MissingService")
        assert CheckResult(f"providers.websocket:{owner}:/raw:raw", "failed") in (
            result.checks
        )


def test_native_websocket_routes_are_part_of_a_complete_report() -> None:
    async def native(socket: FastAPIWebSocket, value: Inject[GateValue]) -> None:
        await socket.accept()
        await socket.send_text(type(value).__name__)
        await socket.close()

    router = APIRouter()
    router.websocket("/raw", name="raw")(native)
    feature = Feature(name="live", routers=[router], providers=[scoped_provider()])
    app = Composition(features=[feature]).build(FastAPI())
    app.add_api_websocket_route("/late", native, name="late")

    report = check_app(app)

    assert report.issues == ()
    assert report.complete
    assert {
        CheckResult("providers.websocket:live:/raw:raw", "passed"),
        CheckResult("providers.websocket:<application>:/late:late", "passed"),
    } <= set(report.checks)
    with TestClient(app) as client, client.websocket_connect("/late") as socket:
        assert socket.receive_text() == "GateValue"


def test_native_websocket_route_with_a_foreign_container_is_skipped() -> None:
    async def native(socket: FastAPIWebSocket, value: Inject[GateValue]) -> None:
        await socket.close()

    router = APIRouter()
    router.websocket("/raw", name="raw")(native)
    app = FastAPI()
    setup_dishka(make_async_container(scoped_provider()), app)

    report = Composition(features=[Feature(name="live", routers=[router])]).check(app)

    [result] = [check for check in report.checks if check.status == "skipped"]
    assert result.name == "providers.websocket:live:/raw:raw"
    assert result.reason is not None and "own Dishka container" in result.reason


def test_binary_stream_with_an_unbound_service_fails_the_build() -> None:
    router = Router()

    @router.stream("/frames")
    async def frames(service: Inject[MissingService]) -> AsyncIterator[bytes]:
        yield b"frame"

    [issue] = websocket_report(router).issues

    assert issue.code == "canon.providers.E002"
    assert issue.locations[0] == "WEBSOCKET /frames (frames)"


@pytest.mark.parametrize("kind", ["socket", "stream", "method"])
def test_websocket_gate_with_an_unbound_service_closes_its_operations(
    kind: str,
) -> None:
    router = Router(
        namespace="live",
        requires=needs_missing_service,
        websocket=WebSocket("/ws") if kind == "method" else None,
    )

    async def echo(message: str) -> str:
        return message

    async def frames() -> AsyncIterator[bytes]:
        yield b"frame"

    match kind:
        case "socket":
            router.socket("/ws")(echo)
        case "stream":
            router.stream("/ws")(frames)
        case _:
            router.ws.method()(echo)
    report = websocket_report(router)

    [issue] = report.issues
    assert issue.code == "canon.providers.E002"
    assert issue.locations[0] == "WEBSOCKET /ws"
    [failed] = [check for check in report.checks if check.status == "failed"]
    assert failed.name.startswith("providers.websocket:live:/ws:live.")


def test_socket_injections_from_a_foreign_container_are_skipped_with_a_reason() -> None:
    router = Router()

    @router.socket("/feed")
    async def feed(message: str, service: Inject[MissingService]) -> str:
        return message

    route = attached_route(getattr(router.routes[0], "endpoint", None))
    assert route is not None
    log = CheckLog([], [])
    route.check(
        RouteContext(
            feature="live",
            path="/feed",
            container=None,
            external_container=True,
            available=lambda _key, _scope: False,
            log=log,
        )
    )

    [result] = log.results
    assert result.status == "skipped"
    assert result.reason is not None and "own Dishka container" in result.reason


class TimedRoute(APIRoute):
    pass


class SelfInjectingRoute(APIRoute):
    def __init__(self, path: str, endpoint: Callable[..., Any], **options: Any) -> None:
        @wraps(endpoint)
        async def resolved() -> Any:
            return await endpoint(MissingService())

        resolved.__dict__["__signature__"] = Signature()
        super().__init__(path, resolved, **options)


@pytest.mark.parametrize("route_class", [APIRoute, TimedRoute])
def test_routes_of_other_classes_are_checked_only_when_they_inject(
    route_class: type[APIRoute],
) -> None:
    app = installed_app()
    router = APIRouter(route_class=route_class)

    @router.get("/health")
    async def health() -> str:
        return "ok"

    app.include_router(router)
    plain = check_app(app)

    @router.get("/service")
    async def service(service: Inject[MissingService]) -> None:
        return None

    [issue] = check_app(app).issues

    assert plain.issues == ()
    assert plain.complete
    assert issue.code == "canon.providers.E003"
    assert issue.locations[0] == "GET /service"


def test_route_class_with_its_own_injection_is_skipped() -> None:
    app = installed_app()
    router = APIRouter(route_class=SelfInjectingRoute)

    @router.get("/service")
    async def service(service: FromDishka[MissingService]) -> str:
        return "ok"

    app.include_router(router)
    report = check_app(app)

    assert report.issues == ()
    [skipped] = [check for check in report.checks if check.status == "skipped"]
    assert skipped.name == "providers.http:<application>:GET:/service"
    assert skipped.reason is not None and "SelfInjectingRoute" in skipped.reason


@pytest.mark.parametrize(
    ("exception", "detail", "expected"),
    [
        (
            ValueError,
            None,
            "Error 'invalid_input' maps ValueError, which internal bugs also raise.",
        ),
        (
            KeyError,
            str,
            "Error 'invalid_input' maps KeyError, which internal bugs also raise. "
            "Its detail callable exposes their messages.",
        ),
    ],
)
def test_broad_builtin_exception_mappings_warn(
    exception: type[Exception], detail: Any, expected: str
) -> None:
    invalid = Error(error=exception, status=422, code="invalid_input", detail=detail)
    router = Router(prefix="/items", raises=[invalid])
    router.post("")(lambda: None)
    feature = Feature(name="items", routers=[router])

    report = Composition(features=[feature]).check(FastAPI())

    [issue] = report.issues
    assert (issue.code, issue.severity) == ("canon.errors.W001", "warning")
    assert issue.message == expected
    assert issue.feature_names == ("items",)
    assert not report.has_errors


def test_application_owned_exception_mappings_do_not_warn() -> None:
    class InvalidInput(ValueError):
        pass

    invalid = Error(error=InvalidInput, status=422, code="invalid_input", detail=str)
    router = Router(prefix="/items", raises=[invalid])
    router.post("")(lambda: None)
    feature = Feature(name="items", routers=[router])

    assert Composition(features=[feature]).check(FastAPI()).issues == ()


def test_failed_graph_keeps_the_method_check_names_and_avoids_secondary_errors() -> (
    None
):
    router = Router(namespace="stores", websocket=WebSocket("/ws"))

    @router.ws.method()
    async def read(service: Inject[MissingService]) -> str:
        return "unreachable"

    @router.ws.method()
    async def ping() -> str:
        return "pong"

    def report(providers: list[type[Provider]]) -> CheckReport:
        return Composition(
            features=[Feature(name="stores", routers=[router], providers=providers)],
            router_factory=lambda: Router(prefix="/api"),
        ).check(FastAPI())

    def methods(result: CheckReport) -> dict[str, str]:
        return {
            check.name: check.status
            for check in result.checks
            if check.name.startswith("providers.websocket:")
        }

    blocked = report([BrokenProvider])
    checks = methods(report([]))
    assert checks == {
        "providers.websocket:stores:/api/ws:stores.ping": "passed",
        "providers.websocket:stores:/api/ws:stores.read": "failed",
    }
    assert methods(blocked) == dict.fromkeys(checks, "skipped")
    assert [issue.code for issue in blocked.issues] == ["canon.providers.E001"]
    assert not blocked.complete
    assert {
        check.reason
        for check in blocked.checks
        if check.name.startswith("providers.websocket:")
    } == {"Did not pass: providers"}


def test_injected_endpoint_that_cannot_be_inspected_names_the_failure() -> None:
    async def source(service: MissingService) -> None:
        return None

    async def endpoint() -> None:
        return None

    source.__annotations__["service"] = "UndefinedService"
    endpoint.__dict__.update(__dishka_injected__=True, __dishka_orig_func__=source)
    app = installed_app()
    app.get("/broken")(endpoint)
    report = check_app(app)

    [issue] = report.issues
    assert issue.code == "canon.providers.E003"
    assert issue.locations == ("GET /broken",)
    assert "(ConfigurationError)" in issue.message
    assert "UndefinedService" not in issue.message
    assert not report.complete
