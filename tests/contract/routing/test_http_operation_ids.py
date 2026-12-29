from collections.abc import AsyncIterator
from typing import Any

import pytest
from dishka import Provider, Scope, provide
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from fastapi.sse import EventSourceResponse

from fastapi_canon import Composition, Feature, Router, inspect_app, public
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from tests.fixtures.injected_endpoints import EndpointStore, reader


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("async-object", "AsyncReader"),
        ("sync-object", "SyncReader"),
        ("bound-async", "read"),
        ("bound-sync", "sync_read"),
        ("inherited", "InheritedReader"),
        ("partial-async", "partial"),
        ("keyword-sync", "partial"),
        ("bound-positional", "partial"),
    ],
)
def test_callable_endpoint_names_retain_the_existing_namespace_policy(
    kind: str, expected: str
) -> None:
    class Services(Provider):
        @provide(scope=Scope.REQUEST)
        def store(self) -> EndpointStore:
            return EndpointStore(1)

    endpoint = reader(kind)
    router = Router(requires=public, namespace="api")
    router.get("/read")(endpoint)
    composition = Composition(
        features=[Feature(name="readers", routers=[router], providers=[Services()])]
    )
    app = composition.build(FastAPI())

    operation = inspect_app(app).operation(endpoint)
    assert operation.operation_id == f"api.{expected}"
    assert app.openapi()["paths"]["/read"]["get"]["operationId"] == f"api.{expected}"


@pytest.mark.parametrize("namespace", [None, "projects", "organization.projects"])
def test_http_and_sse_ids_join_the_declaring_namespace_and_route_name(
    namespace: str | None,
) -> None:
    router = Router(requires=public, namespace=namespace, prefix="/unrelated")

    @router.get("/{project_id}", name="route_lookup")
    def get_project(project_id: int) -> int:
        return project_id

    @router.get(
        "/{project_id}/events",
        response_class=EventSourceResponse,
        name="route_subscription",
    )
    async def events(project_id: int) -> AsyncIterator[int]:
        yield project_id

    parent = Router(namespace="parent", prefix="/v1")
    parent.include_router(router)
    app = Composition(features=[Feature(name="feature_name", routers=[parent])]).build(
        FastAPI()
    )
    prefix = f"{namespace}." if namespace is not None else ""
    paths = app.openapi()["paths"]
    assert (
        paths["/v1/unrelated/{project_id}"]["get"]["operationId"]
        == prefix + "route_lookup"
    )
    assert (
        paths["/v1/unrelated/{project_id}/events"]["get"]["operationId"]
        == prefix + "route_subscription"
    )
    assert [operation.operation_id for operation in inspect_app(app).operations] == [
        prefix + "route_lookup",
        prefix + "route_subscription",
    ]


def test_each_method_of_a_named_event_stream_extends_the_route_name() -> None:
    router = Router(requires=public, namespace="session")

    @router.api_route(
        "/updates",
        methods=["GET", "POST"],
        response_class=EventSourceResponse,
        name="watch",
    )
    async def session_updates() -> AsyncIterator[int]:
        yield 1

    app = FastAPI()
    app.include_router(router)
    operations = app.openapi()["paths"]["/updates"]
    assert operations["get"]["operationId"] == "session.watch_get"
    assert operations["post"]["operationId"] == "session.watch_post"


@pytest.mark.parametrize(
    "options", [{}, {"response_class": EventSourceResponse}], ids=["http", "sse"]
)
@pytest.mark.parametrize("name", ["List sessions", "", "session:list", "1st"])
def test_route_name_that_is_not_an_operation_name_fails_at_declaration(
    name: str, options: dict[str, Any]
) -> None:
    router = Router(requires=public, namespace="session")

    async def updates() -> AsyncIterator[int]:
        yield 1

    with pytest.raises(
        ConfigurationError, match="summary= for a title or operation_id="
    ):
        router.get("/sessions", name=name, **options)(updates)


def test_operation_id_allows_a_title_as_route_name() -> None:
    router = Router(requires=public, namespace="session")

    @router.get("/sessions", name="List sessions", operation_id="session.list")
    def sessions() -> list[int]:
        return []

    app = FastAPI()
    app.include_router(router)
    operation = app.openapi()["paths"]["/sessions"]["get"]
    assert operation["operationId"] == "session.list"


@pytest.mark.parametrize("name", ["auth:jwt.login", "same"])
def test_included_native_routes_keep_their_function_names(name: str) -> None:
    child = APIRouter()

    @child.post("/login", name=name)
    def login() -> str:
        return "token"

    @child.post("/logout", name=name)
    def logout() -> None: ...

    nested = APIRouter()
    nested.include_router(child)
    parent = Router(namespace="auth", include=[nested])
    app = Composition(features=[Feature(name="auth", routers=[parent])]).build(
        FastAPI()
    )
    paths = app.openapi()["paths"]
    assert [paths[path]["post"]["operationId"] for path in ("/login", "/logout")] == [
        "auth.login",
        "auth.logout",
    ]


def test_explicit_operation_ids_override_automatic_http_and_sse_names() -> None:
    router = Router(requires=public, namespace="projects")

    @router.get("/current", operation_id="stable.read")
    def renamed_read() -> str:
        return "current"

    @router.get(
        "/updates", response_class=EventSourceResponse, operation_id="stable.events"
    )
    async def renamed_events() -> AsyncIterator[str]:
        yield "updated"

    app = FastAPI()
    app.include_router(router)
    paths = app.openapi()["paths"]
    assert paths["/current"]["get"]["operationId"] == "stable.read"
    assert paths["/updates"]["get"]["operationId"] == "stable.events"


def test_custom_id_generator_is_shared_with_streams() -> None:
    def generate_id(route: APIRoute) -> str:
        return f"custom.{route.name}"

    router = Router(
        requires=public, namespace="projects", generate_unique_id_function=generate_id
    )

    @router.get("/current", name="read")
    def current() -> str:
        return "current"

    @router.get("/updates", response_class=EventSourceResponse, name="watch")
    async def updates() -> AsyncIterator[str]:
        yield "updated"

    app = FastAPI()
    app.include_router(router)
    paths = app.openapi()["paths"]
    assert paths["/current"]["get"]["operationId"] == "custom.read"
    assert paths["/updates"]["get"]["operationId"] == "custom.watch"


def test_parent_names_included_native_fastapi_endpoints() -> None:
    child = APIRouter()

    @child.get("/native")
    def native() -> str:
        return "native"

    parent = Router(namespace="parent")
    parent.include_router(child)
    app = FastAPI()
    app.include_router(parent)
    assert app.openapi()["paths"]["/native"]["get"]["operationId"] == "parent.native"


def test_duplicate_ids_block_composition_before_application_mutation() -> None:
    router = Router(requires=public, namespace="projects")

    def events() -> str:
        return "updated"

    router.get("/current")(events)
    router.get("/archive")(events)
    composition = Composition(features=[Feature(name="projects", routers=[router])])
    app = FastAPI()
    routes = tuple(app.routes)

    with pytest.raises(
        FeatureConfigurationError, match=r"Duplicate operation ID 'projects\.events'"
    ):
        composition.build(app)
    assert tuple(app.routes) == routes
    assert app.openapi_schema is None


def test_distinct_namespaces_allow_reusing_an_endpoint() -> None:
    first = Router(requires=public, namespace="projects")
    second = Router(requires=public, namespace="archive")

    def events() -> str:
        return "updated"

    first.get("/current")(events)
    second.get("/archive")(events)
    app = Composition(
        features=[Feature(name="projects", routers=[first, second])]
    ).build(FastAPI())
    paths = app.openapi()["paths"]
    assert paths["/current"]["get"]["operationId"] == "projects.events"
    assert paths["/archive"]["get"]["operationId"] == "archive.events"


def test_repeated_router_mounts_do_not_add_suffixes_to_operation_ids() -> None:
    router = Router(requires=public, namespace="projects")

    @router.get("/events")
    def events() -> str:
        return "updated"

    parent = Router()
    parent.include_router(router, prefix="/current")
    parent.include_router(router, prefix="/archive")
    report = Composition(features=[Feature(name="projects", routers=[parent])]).check(
        FastAPI()
    )
    assert report.has_errors
    (issue,) = report.issues
    assert issue.message == "Duplicate operation ID 'projects.events'"
    assert issue.locations == ("GET /current/events", "GET /archive/events")


def test_explicit_and_automatic_operation_ids_share_the_collision_check() -> None:
    router = Router(requires=public, namespace="projects")

    @router.get("/current")
    def events() -> str:
        return "updated"

    @router.get(
        "/events", response_class=EventSourceResponse, operation_id="projects.events"
    )
    async def subscription() -> AsyncIterator[str]:
        yield "updated"

    report = Composition(features=[Feature(name="projects", routers=[router])]).check(
        FastAPI()
    )
    assert report.has_errors
    (issue,) = report.issues
    assert issue.message == "Duplicate operation ID 'projects.events'"
    assert issue.locations == ("GET /current", "GET /events")


def test_multi_method_declarations_require_distinct_operation_ids() -> None:
    router = Router(requires=public, namespace="projects")

    @router.api_route("/current", methods=["GET", "POST"])
    def current() -> str:
        return "current"

    composition = Composition(features=[Feature(name="projects", routers=[router])])
    report = composition.check(FastAPI())
    assert report.has_errors
    (issue,) = report.issues
    assert issue.code == "canon.routing.E002"
    assert issue.locations == ("GET /current", "POST /current")
