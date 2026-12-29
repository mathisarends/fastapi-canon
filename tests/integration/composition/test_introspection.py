import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from dataclasses import FrozenInstanceError, asdict
from functools import wraps
from typing import Annotated, cast

import pytest
from dishka import FromDishka, Provider, Scope, provide
from dishka.integrations.fastapi import DishkaRoute
from fastapi import APIRouter, Depends, FastAPI, WebSocket as FastAPIWebSocket
from fastapi.sse import EventSourceResponse
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from fastapi_canon import (
    Composition,
    Error,
    ErrorOptions,
    Feature,
    Inject,
    Router,
    WebSocket,
    authenticated,
    gate,
    inspect_app,
    public as public_access,
)
from fastapi_canon.diagnostics import WebSocketInfo
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.integrations import Peer


class NotAuthenticated(Exception):
    pass


class ProjectMissing(Exception):
    pass


class ProjectService:
    name = "project"


def require_authenticated_user() -> None:
    return None


def require_project() -> None:
    return None


def test_snapshot_records_effective_paths_dependencies_and_error_origins() -> None:
    auth_error = Error(
        error=NotAuthenticated,
        code="authentication_required",
        status=401,
        title="Authentication required",
    )
    project_error = Error(
        error=ProjectMissing,
        code="project_missing",
        status=404,
        title="Project missing",
    )
    router = Router(requires=public_access, prefix="/projects")
    router.get(
        "/{project_id}",
        operation_id="projects.get",
        raises=[project_error],
        dependencies=[Depends(require_project)],
    )(lambda project_id: {"id": project_id})
    composition = Composition(
        features=(Feature(name="projects", routers=[router]),),
        errors=ErrorOptions(type_base="https://example.test/problems"),
        router_factory=lambda: Router(
            prefix="/api/v1",
            raises=[auth_error],
            dependencies=[Depends(require_authenticated_user)],
        ),
    )
    app = composition.build(FastAPI())

    snapshot = inspect_app(app)
    operation = snapshot.operation_by_id("projects.get")

    assert operation.feature_name == "projects"
    assert operation.path == "/api/v1/projects/{project_id}"
    assert operation.methods == ("GET",)
    assert [
        (dep.name.rsplit(".", 1)[-1], dep.origin) for dep in operation.dependencies
    ] == [
        ("require_authenticated_user", "composition.router_factory"),
        ("require_project", "operation"),
    ]
    assert [
        (error.code, error.type_uri, error.status, error.origin)
        for error in operation.errors
    ] == [
        (
            "authentication_required",
            "https://example.test/problems/authentication_required",
            401,
            "composition.router_factory",
        ),
        (
            "project_missing",
            "https://example.test/problems/project_missing",
            404,
            "operation",
        ),
    ]
    assert snapshot.features[0].operations == (operation,)
    with pytest.raises(FrozenInstanceError):
        operation.path = "/changed"
    copied = asdict(snapshot)
    copied["operations"][0]["path"] = "/changed"
    assert (
        snapshot.operation_by_id("projects.get").path == "/api/v1/projects/{project_id}"
    )
    with TestClient(app) as client:
        assert client.get("/api/v1/projects/1").json() == {"id": "1"}
    document = app.openapi()
    assert (
        document["paths"][operation.path]["get"]["operationId"]
        == operation.operation_id
    )
    assert "x-canon-provenance" not in str(document)


def test_nested_router_prefixes_and_hidden_routes_are_described() -> None:
    child = Router(
        requires=public_access,
        prefix="/projects",
        dependencies=[Depends(require_project)],
    )
    child.get("", operation_id="projects.list")(list)
    child.get("/internal", operation_id="projects.internal", include_in_schema=False)(
        lambda: "ok"
    )
    parent = APIRouter(prefix="/workspace")
    parent.include_router(child, prefix="/v2")
    composition = Composition(
        features=(Feature(name="projects", routers=[parent]),),
        router_factory=lambda: Router(prefix="/api"),
    )
    app = composition.build(FastAPI())

    info = inspect_app(app)
    operation = info.operation_by_id("projects.list")
    hidden = info.operation_by_id("projects.internal")

    assert operation.path == "/api/workspace/v2/projects"
    assert operation.dependencies[0].origin == "router"
    assert hidden.path == "/api/workspace/v2/projects/internal"
    assert not hidden.include_in_schema
    assert hidden.path not in app.openapi()["paths"]
    assert info.features[0].name == "projects"


def test_inspect_requires_an_installation_and_keeps_a_snapshot() -> None:
    router = Router(requires=public_access)
    router.get("/first", operation_id="first")(lambda: "first")
    composition = Composition(features=(Feature(name="projects", routers=[router]),))
    app = FastAPI()
    with pytest.raises(FeatureConfigurationError, match="Apply a Composition"):
        inspect_app(app)
    composition.build(app)
    snapshot = inspect_app(app)
    router.get("/later", operation_id="later")(lambda: "later")
    assert inspect_app(app).operation_by_id("later").feature_name == "<application>"
    assert tuple(operation.operation_id for operation in snapshot.operations) == (
        "first",
    )
    with pytest.raises(LookupError, match="found 0"):
        snapshot.operation_by_id("later")
    with pytest.raises(FeatureConfigurationError, match="FastAPI instance"):
        inspect_app(router)  # type: ignore[arg-type]  # Rejects a non-application argument.


def test_annotated_dependencies_keep_their_declaration_origins() -> None:
    pytest.importorskip("fastapi", minversion="0.167.0")
    router = Router(requires=public_access)
    router.get(
        "/projects",
        operation_id="projects.list",
        dependencies=[Annotated[None, Depends(require_project)]],
    )(list)
    app = FastAPI(dependencies=[Annotated[None, Depends(require_authenticated_user)]])
    Composition(features=[Feature(name="projects", routers=[router])]).build(app)

    operation = inspect_app(app).operation_by_id("projects.list")
    assert [
        (dep.name.rsplit(".", 1)[-1], dep.origin) for dep in operation.dependencies
    ] == [
        ("require_authenticated_user", "application"),
        ("require_project", "operation"),
    ]


def test_application_and_factory_dependencies_keep_their_origins() -> None:
    router = Router(requires=public_access)
    router.get("/projects", operation_id="projects.list")(list)
    app = FastAPI(dependencies=[Depends(require_authenticated_user)])
    composition = Composition(
        features=(Feature(name="projects", routers=[router]),),
        router_factory=lambda: Router(
            prefix="/api", dependencies=[Depends(require_project)]
        ),
    )
    composition.build(app)
    operation = inspect_app(app).operation_by_id("projects.list")
    assert operation.path == "/api/projects"
    assert [
        (dep.name.rsplit(".", 1)[-1], dep.origin) for dep in operation.dependencies
    ] == [
        ("require_authenticated_user", "application"),
        ("require_project", "composition.router_factory"),
    ]
    assert (
        app.openapi()["paths"][operation.path]["get"]["operationId"]
        == operation.operation_id
    )


def test_path_converters_share_openapi_paths_and_inherited_contracts() -> None:
    failure = Error(
        error=NotAuthenticated,
        code="authentication_required",
        status=401,
        title="Authentication required",
    )
    router = Router(requires=public_access)
    router.get("/files/{path:path}", operation_id="files.get")(lambda path: path)
    composition = Composition(
        features=(Feature(name="files", routers=[router]),),
        errors=ErrorOptions(type_base="https://example.test/problems"),
        router_factory=lambda: Router(raises=[failure]),
    )
    app = composition.build(FastAPI())
    operation = inspect_app(app).operation_by_id("files.get")
    assert operation.path == "/files/{path}"
    assert operation.errors[0].code == "authentication_required"
    assert "401" in app.openapi()["paths"][operation.path]["get"]["responses"]


def test_mounted_applications_keep_their_own_ownership_boundary() -> None:
    external = FastAPI()
    external.get("/external", operation_id="external.get")(lambda: "external")
    router = Router(requires=public_access)
    router.get("/projects", operation_id="projects.list")(list)
    router.mount("/mounted", external)
    composition = Composition(features=(Feature(name="projects", routers=[router]),))
    app = composition.build(FastAPI())
    description = inspect_app(app)
    assert tuple(op.operation_id for op in description.operations) == ("projects.list",)
    assert composition.check(app).complete


def test_endpoint_lookup_uses_the_registered_symbol_and_keeps_exports_data_only() -> (
    None
):
    calls: list[str] = []

    def get_project() -> str:
        calls.append("called")
        return "project"

    @wraps(get_project)
    def wrapped_project() -> str:
        return get_project()

    child = Router(requires=public_access, prefix="/projects")
    child.get("/current", operation_id="projects.get")(wrapped_project)
    parent = APIRouter(prefix="/v1")
    parent.include_router(child)
    composition = Composition(
        service="api", features=(Feature(name="projects", routers=[parent]),)
    )
    app = composition.build(FastAPI())
    description = inspect_app(app)

    operation = description.operation(wrapped_project)
    assert operation.path == "/v1/projects/current"
    assert operation is description.operation_by_id("projects.get")
    assert calls == []
    with pytest.raises(LookupError, match="found 0"):
        description.operation(get_project)
    exported = asdict(description)
    assert set(exported) == {
        "service",
        "features",
        "operations",
        "mcp_endpoints",
        "websockets",
    }
    assert exported["service"] == {"name": "api", "version": None, "environment": None}
    assert (
        json.loads(json.dumps(exported))["operations"][0]["operation_id"]
        == "projects.get"
    )


def test_endpoint_lookup_reports_every_ambiguous_registration() -> None:
    def get_project() -> str:
        return "project"

    router = Router(requires=public_access)
    router.get("/projects", operation_id="projects.get")(get_project)
    router.get("/archive", operation_id="archive.get")(get_project)
    composition = Composition(features=(Feature(name="projects", routers=[router]),))
    description = inspect_app(composition.build(FastAPI()))

    with pytest.raises(LookupError, match="found 2: GET /projects, GET /archive"):
        description.operation(get_project)
    assert description.operation_by_id("archive.get").path == "/archive"


def test_endpoint_lookup_keeps_the_declared_symbol_with_dishka_routes() -> None:
    router = Router(requires=public_access, route_class=DishkaRoute)
    provider = Provider()
    provider.provide(ProjectService, scope=Scope.REQUEST)

    @router.get("/projects", operation_id="projects.get")
    async def get_project(service: FromDishka[ProjectService]) -> str:
        return service.name

    composition = Composition(
        features=(Feature(name="projects", routers=[router], providers=[provider]),)
    )
    app = composition.build(FastAPI())
    operation = inspect_app(app).operation(get_project)
    assert operation.operation_id == "projects.get"
    assert operation.path == "/projects"
    with TestClient(app) as client:
        assert client.get(operation.path).json() == "project"


@pytest.mark.parametrize("injected", [False, True])
@pytest.mark.parametrize("synchronous", [False, True])
@pytest.mark.parametrize("operation_id", [None, "stable.events"])
def test_sse_lookup_keeps_declarations_across_inclusion_and_injection(  # noqa: C901, PLR0915 -- one scenario with shared setup
    injected: bool,
    synchronous: bool,
    operation_id: str | None,
) -> None:
    calls: list[str] = []

    class Services(Provider):
        @provide(scope=Scope.APP)
        def service(self) -> ProjectService:
            calls.append("provider")
            return ProjectService()

    child = Router(requires=public_access, prefix="/projects", namespace="projects")
    match synchronous, injected:
        case False, False:

            @child.get(
                "/events", response_class=EventSourceResponse, operation_id=operation_id
            )
            async def events() -> AsyncIterator[str]:
                calls.append("generator")
                yield "project"
        case False, True:

            @child.get(
                "/events", response_class=EventSourceResponse, operation_id=operation_id
            )
            async def events(service: Inject[ProjectService]) -> AsyncIterator[str]:
                calls.append("generator")
                yield service.name
        case True, False:

            @child.get(
                "/events", response_class=EventSourceResponse, operation_id=operation_id
            )
            def events() -> Iterator[str]:
                calls.append("generator")
                yield "project"
        case True, True:

            @child.get(
                "/events", response_class=EventSourceResponse, operation_id=operation_id
            )
            def events(service: Inject[ProjectService]) -> Iterator[str]:
                calls.append("generator")
                yield service.name

    parent = Router(prefix="/v1")
    parent.include_router(child)
    composition = Composition(
        features=[Feature(name="streams", routers=[parent], providers=[Services()])],
        router_factory=lambda: Router(prefix="/api"),
    )
    app = composition.build(FastAPI())
    description = inspect_app(app)
    operation = description.operation(events)

    assert operation.feature_name == "streams"
    assert operation.path == "/api/v1/projects/events"
    assert operation.methods == ("GET",)
    assert operation.operation_id == (operation_id or "projects.events")
    assert description.operation_by_id(operation.operation_id) is operation
    assert calls == []
    exported = json.loads(json.dumps(asdict(description)))
    assert set(exported) == {
        "service",
        "features",
        "operations",
        "mcp_endpoints",
        "websockets",
    }
    assert exported["service"] is None
    schema = json.loads(json.dumps(app.openapi()))
    assert (
        schema["paths"][operation.path]["get"]["operationId"] == operation.operation_id
    )

    @child.get("/later", response_class=EventSourceResponse)
    async def later() -> AsyncIterator[str]:
        yield "later"

    assert description.operations == (operation,)
    assert inspect_app(app).operation(later).feature_name == "<application>"
    with pytest.raises(LookupError, match="found 0"):
        description.operation(later)

    async def scenario() -> None:
        async with (
            asyncio.timeout(5),
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app), base_url="http://test", timeout=5
            ) as client,
        ):
            response = await client.get(operation.path)
            assert response.status_code == 200
            assert 'data: "project"' in response.text
            assert "canon.complete" in response.text

    asyncio.run(scenario())
    assert calls == (["provider", "generator"] if injected else ["generator"])


def test_sse_lookup_keeps_an_explicit_user_decorator() -> None:
    calls: list[str] = []

    async def source() -> AsyncIterator[str]:
        calls.append("generator")
        yield "project"

    @wraps(source)
    async def decorated() -> AsyncIterator[str]:
        async for item in source():
            yield item

    attributes = dict(vars(decorated))
    router = Router(requires=public_access)
    router.get("/events", response_class=EventSourceResponse, operation_id="events")(
        decorated
    )
    composition = Composition(features=[Feature(name="streams", routers=[router])])
    description = inspect_app(composition.build(FastAPI()))

    assert description.operation(decorated).path == "/events"
    with pytest.raises(LookupError, match="found 0"):
        description.operation(source)
    assert vars(decorated) == attributes
    assert calls == []


def test_sse_lookup_rejects_ambiguous_declarations() -> None:
    calls: list[str] = []

    async def events() -> AsyncIterator[str]:
        calls.append("generator")
        yield "project"

    router = Router(requires=public_access)
    router.get(
        "/first", response_class=EventSourceResponse, operation_id="first.events"
    )(events)
    router.get(
        "/second", response_class=EventSourceResponse, operation_id="second.events"
    )(events)
    composition = Composition(features=[Feature(name="streams", routers=[router])])
    description = inspect_app(composition.build(FastAPI()))

    with pytest.raises(LookupError, match="found 2: GET /first, GET /second"):
        description.operation(events)
    assert description.operation_by_id("first.events").path == "/first"
    assert description.operation_by_id("second.events").path == "/second"
    assert calls == []


def test_stream_lookup_preserves_explicit_dishka_declarations() -> None:
    calls: list[str] = []

    class Services(Provider):
        @provide(scope=Scope.APP)
        def service(self) -> ProjectService:
            calls.append("provider")
            return ProjectService()

    router = Router(requires=public_access, namespace="legacy", route_class=DishkaRoute)

    @router.get("/events", response_class=EventSourceResponse)
    async def events(service: FromDishka[ProjectService]) -> AsyncIterator[str]:
        calls.append("generator")
        yield service.name

    composition = Composition(
        features=[Feature(name="streams", routers=[router], providers=[Services()])]
    )
    description = inspect_app(composition.build(FastAPI()))

    operation = description.operation(events)
    assert operation.operation_id == "legacy.events"
    assert operation.path == "/events"
    assert description.operation_by_id("legacy.events") is operation
    assert calls == []


def test_operations_list_their_effective_gates_on_every_transport() -> None:
    class User:
        pass

    @authenticated(denied=Error(error=NotAuthenticated, status=401, code="login"))
    async def signed_in() -> User:
        return User()

    @gate(requires=signed_in)
    async def admin() -> bool:
        return True

    router = Router(prefix="/projects", namespace="projects")
    public = Router(prefix="/health", namespace="health")
    chat = Router(namespace="chat", websocket=WebSocket("/ws"))

    @router.get("", requires=admin)
    async def list_projects() -> list[str]:
        return []

    @router.get("/events", response_class=EventSourceResponse)
    async def events() -> AsyncIterator[int]:
        yield 1

    @router.socket("/messages", name="messages")
    async def messages(message: str) -> str:
        return message

    @chat.ws.method(requires=admin)
    async def write() -> str:
        return "written"

    @chat.ws.stream(requires=public_access)
    async def updates() -> AsyncIterator[int]:
        yield 1

    @public.get("")
    async def get() -> str:
        return "ok"

    router.include_router(chat)
    app = Composition(
        features=[
            Feature(name="projects", routers=[router]),
            Feature(name="health", routers=[public]),
        ],
        router_factory=lambda: Router(requires=signed_in),
    ).build(FastAPI())
    ungated = Composition(
        features=[Feature(name="health", routers=[public])],
        router_factory=lambda: Router(requires=public_access),
    ).build(FastAPI())

    projects, _ = inspect_app(app).features
    gates = {
        operation.operation_id: operation.gates
        for operation in (*projects.operations, *projects.websocket_operations)
    }
    public_operations = {
        operation.operation_id
        for feature in inspect_app(ungated).features
        for operation in (*feature.operations, *feature.websocket_operations)
        if not operation.gates
    }

    assert gates == {
        "projects.list_projects": ("signed_in", "admin"),
        "projects.events": ("signed_in",),
        "projects.messages": ("signed_in",),
        "chat.write": ("signed_in", "admin"),
        "chat.updates": ("signed_in",),
    }
    assert [op.methods for op in projects.websocket_operations] == [("WEBSOCKET",)] * 3
    assert public_operations == {"health.get"}


def test_application_routes_are_listed_apart_from_the_features() -> None:
    class User:
        pass

    @authenticated(denied=Error(error=NotAuthenticated, status=401, code="login"))
    async def signed_in() -> User:
        return User()

    async def native(socket: FastAPIWebSocket) -> None:
        await socket.close()

    probes = Router(requires=public_access, prefix="/probes", namespace="probes")
    probes.get("/live", operation_id="live")(lambda: "ok")
    probes.get("/admin", operation_id="admin", requires=signed_in)(lambda: "ok")
    projects = Router(prefix="/projects", namespace="projects", requires=signed_in)
    projects.get("", operation_id="list")(list)

    @projects.socket("/feed")
    async def feed(message: str) -> str:
        return message

    app = FastAPI(dependencies=[Depends(require_project)])
    app.include_router(probes)
    Composition(
        prefix="/api", features=[Feature(name="projects", routers=[projects])]
    ).build(app)
    app.get("/debug", operation_id="debug", include_in_schema=False)(native)
    app.add_api_websocket_route("/raw", native, name="raw")

    description = inspect_app(app)
    declared, application = description.features
    public = {
        operation.operation_id
        for feature in description.features
        for operation in (*feature.operations, *feature.websocket_operations)
        if not operation.gates
    }

    assert (declared.name, application.name) == ("projects", "<application>")
    assert len(declared.operations) == len(declared.websocket_operations) == 1
    assert len(application.operations) == 3
    assert public == {"live", "debug", "raw"}
    assert [op.path for op in application.operations if not op.gates] == [
        "/probes/live",
        "/debug",
    ]
    assert description.operation(native).path == "/debug"
    assert {
        (item.name.rsplit(".", 1)[-1], item.origin)
        for op in application.operations
        for item in op.dependencies
        if not op.gates
    } == {("require_project", "application")}


@pytest.mark.parametrize("inherited", [False, True])
def test_late_route_with_an_undeclared_error_names_the_route_and_the_fix(
    inherited: bool,
) -> None:
    missing = Error(error=ProjectMissing, status=404, code="project_missing")
    late = Router(requires=public_access, raises=[missing] if inherited else [])
    late.get("/late", operation_id="late", raises=[] if inherited else [missing])(list)

    def built(raises: list[Error[ProjectMissing]]) -> FastAPI:
        feature = Feature(name="projects", routers=[Router()], raises=raises)
        app = Composition(features=[feature]).build(FastAPI())
        app.include_router(late)
        return app

    with pytest.raises(ConfigurationError, match=r"'/late'.*Feature\(raises="):
        inspect_app(built([]))
    [error] = inspect_app(built([missing])).operation_by_id("late").errors
    assert error.code == "project_missing"


def test_operation_ids_find_websocket_and_webrtc_operations() -> None:
    cameras = Router(requires=public_access, prefix="/cameras", namespace="cam")
    chat = Router(requires=public_access, namespace="chat")

    @cameras.webrtc("/live")
    async def session() -> AsyncIterator[Peer]:
        yield cast(Peer, None)

    @cameras.socket("/events")
    async def events(message: str) -> str:
        return message

    @chat.ws.method()
    async def read() -> str:
        return "message"

    chat.get("/chat", operation_id="chat.read")(read)
    description = inspect_app(
        Composition(
            websocket=WebSocket(requires=public_access),
            features=[Feature(name="live", routers=[cameras, chat])],
        ).build(FastAPI())
    )

    assert description.operation_by_id("cam.session").path == "/cameras/live"
    assert description.operation_by_id("cam.events").path == "/cameras/events"
    with pytest.raises(LookupError, match="found 2: GET /chat, WEBSOCKET /ws"):
        description.operation_by_id("chat.read")
    assert description.operation(read).path == "/chat"
    with pytest.raises(LookupError, match="WebSocket operations by ID"):
        description.operation(events)


def test_native_websocket_routes_are_listed_without_gates() -> None:
    async def native(socket: FastAPIWebSocket) -> None:
        await socket.close()

    router = APIRouter()
    router.add_websocket_route("/raw", native, name="raw")
    router.add_api_websocket_route("/native", native, name="native")
    app = Composition(features=[Feature(name="live", routers=[router])]).build(
        FastAPI()
    )

    [feature] = inspect_app(app).features

    assert [
        (operation.operation_id, operation.path, operation.gates)
        for operation in feature.websocket_operations
    ] == [("raw", "/raw", ()), ("native", "/native", ())]


def test_inspection_lists_the_prefixed_websocket_connection() -> None:
    chat = Router(requires=public_access, namespace="chat")

    @chat.ws.method()
    async def read() -> str:
        return "message"

    app = Composition(
        websocket=WebSocket(requires=public_access),
        prefix="/api",
        features=[Feature(name="chat", routers=[chat])],
    ).build(FastAPI())

    connection = WebSocketInfo("/api/ws", "connection", methods=("chat.read",))
    assert inspect_app(app).websockets == (connection,)
