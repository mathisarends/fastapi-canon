import pytest
from dishka import Provider, Scope, provide
from fastapi import FastAPI
from fastmcp import FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier

from fastapi_canon import (
    Application,
    Error,
    Feature,
    Inject,
    Router,
    authenticated,
    check_app,
    gate,
    inspect_app,
    public,
)
from fastapi_canon.diagnostics import (
    ErrorInfo,
    McpEndpointInfo,
    McpMountInfo,
    McpOperationInfo,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.mcp import Mcp, McpMount, McpRoutes
from fastapi_canon.routing import Requirements


class Catalog:
    pass


class Config:
    pass


class CatalogProvider(Provider):
    catalog = provide(Catalog, scope=Scope.REQUEST)


class ConfigProvider(Provider):
    config = provide(Config, scope=Scope.APP)


class LoginRequired(Exception):
    pass


class User:
    pass


@authenticated(denied=Error(error=LoginRequired, status=401, code="login_required"))
async def signed_in() -> User:
    return User()


def catalog_router() -> Router:
    router = Router(namespace="sonos")
    mcp = router.mcp

    @mcp.tool()
    async def play(room: str, catalog: Inject[Catalog], config: Inject[Config]) -> str:
        return room

    @mcp.resource("catalog://rooms")
    async def rooms(catalog: Inject[Catalog]) -> str:
        return "rooms"

    @mcp.prompt()
    async def suggest(catalog: Inject[Catalog]) -> str:
        return "Suggest a room"

    return router


def sonos(*providers: type[Provider], router: Router | None = None) -> Feature:
    routers = [router or catalog_router()]
    return Feature(name="sonos", routers=routers, providers=providers)


def mounted() -> Feature:
    mount = McpMount(server=FastMCP("Plain"), namespace="plain")
    return Feature(name="plain", providers=[ConfigProvider], integrations=[mount])


def test_tool_without_a_provider_fails_before_startup() -> None:
    composition = Application(features=[sonos(CatalogProvider)], integrations=[Mcp()])

    report = composition.check(FastAPI())

    [issue] = report.issues
    assert issue.code == "canon.providers.E008"
    assert issue.feature_names == ("sonos",)
    assert issue.locations == ("MCP sonos (tool 'play')", f"{__name__}.Config")
    assert {check.name: check.status for check in report.checks}[
        "providers.mcp:sonos:sonos"
    ] == "failed"
    with pytest.raises(FeatureConfigurationError, match=r"tool 'play'.*Config"):
        composition.build(FastAPI())


def test_missing_resource_and_prompt_services_are_named() -> None:
    report = Application(features=[sonos(ConfigProvider)], integrations=[Mcp()]).check(
        FastAPI()
    )

    assert [issue.locations[0] for issue in report.issues] == [
        "MCP sonos (tool 'play')",
        "MCP sonos (resource 'catalog://rooms')",
        "MCP sonos (prompt 'suggest')",
    ]


def test_complete_app_passes_the_dependency_check() -> None:
    feature = sonos(CatalogProvider, ConfigProvider)
    app = Application(features=[feature], integrations=[Mcp()]).build(FastAPI())

    report = check_app(app)

    assert report.issues == ()
    assert report.complete
    assert {check.name: check.status for check in report.checks}[
        "providers.mcp:sonos:sonos"
    ] == "passed"


def test_mounted_server_needs_no_dependency_check() -> None:
    report = Application(features=[mounted()], integrations=[Mcp()]).check(FastAPI())

    assert report.issues == ()
    assert report.complete
    assert [
        check.name for check in report.checks if "providers.mcp" in check.name
    ] == []


def test_broad_exceptions_in_mcp_errors_warn_once() -> None:
    shared = Error(error=ValueError, status=422, code="invalid_input", detail=str)
    missing = Error(error=KeyError, status=404, code="missing_key")
    router = Router(namespace="sonos", raises=[shared])

    @router.mcp.tool()
    async def heating(room: str) -> str:
        return room

    @router.mcp.tool(raises=[missing])
    async def lights(room: str) -> str:
        return room

    report = Application(features=[sonos(router=router)], integrations=[Mcp()]).check(
        FastAPI()
    )

    assert [
        (issue.code, issue.severity, issue.feature_names, issue.message)
        for issue in report.issues
    ] == [
        (
            "canon.errors.W001",
            "warning",
            ("sonos",),
            "Error 'invalid_input' maps ValueError, which internal bugs also raise. "
            "Its detail callable exposes their messages.",
        ),
        (
            "canon.errors.W001",
            "warning",
            ("sonos",),
            "Error 'missing_key' maps KeyError, which internal bugs also raise.",
        ),
    ]


def gated(mcp: Mcp, *, requires: object = signed_in) -> Application:
    return Application(
        features=[mounted()],
        router_factory=lambda: Router(requires=requires),  # type: ignore[arg-type]  # Empty requirements under test.
        integrations=[mcp],
    )


def test_root_gates_without_mcp_authentication_warn() -> None:
    app = gated(Mcp()).build(FastAPI())

    report = check_app(app)

    [issue] = report.issues
    assert (issue.code, issue.severity) == ("canon.mcp.W001", "warning")
    assert issue.message == (
        "The root router requires signed_in, but the MCP endpoint at /mcp "
        "has no authentication"
    )
    assert issue.hint == "Set McpMount(requires=...) or pass Mcp(auth=...)."
    assert issue.feature_names == ("plain",)
    assert inspect_app(app).mcp_endpoints == (
        McpEndpointInfo(
            "/mcp", authenticated=False, mounts=(McpMountInfo("plain", "plain"),)
        ),
    )


def test_the_warning_and_the_mount_show_the_composition_prefix() -> None:
    composition = Application(
        features=[mounted()],
        router_factory=lambda: Router(prefix="/api/v1", requires=signed_in),
        integrations=[Mcp(path="/agent")],
    )
    app = composition.build(FastAPI())

    [issue] = check_app(app).issues

    assert issue.code == "canon.mcp.W001"
    assert "the MCP endpoint at /api/v1/agent has no authentication" in issue.message
    assert issue.locations == ("MCP /api/v1/agent",)
    assert inspect_app(app).mcp_endpoints == (
        McpEndpointInfo(
            "/api/v1/agent",
            authenticated=False,
            mounts=(McpMountInfo("plain", "plain"),),
        ),
    )


def test_mcp_authentication_clears_the_warning() -> None:
    verifier = StaticTokenVerifier(tokens={"secret": {"client_id": "agent"}})
    app = gated(Mcp(auth=verifier, path="/agent")).build(FastAPI())

    assert check_app(app).issues == ()
    assert inspect_app(app).mcp_endpoints == (
        McpEndpointInfo(
            "/agent", authenticated=True, mounts=(McpMountInfo("plain", "plain"),)
        ),
    )


def test_mcp_authentication_factory_clears_the_warning() -> None:
    verifier = StaticTokenVerifier(tokens={"secret": {"client_id": "agent"}})
    composition = gated(Mcp(auth_factory=lambda container: verifier))

    assert composition.check(FastAPI()).issues == ()


def test_root_router_without_gates_does_not_warn() -> None:
    assert gated(Mcp(), requires=()).check(FastAPI()).issues == ()


def test_application_gate_protects_the_mount_without_endpoint_authentication() -> None:
    application = Application(
        features=[mounted()], requires=signed_in, integrations=[Mcp()]
    )

    assert application.check(FastAPI()).issues == ()
    [endpoint] = inspect_app(application.build(FastAPI())).mcp_endpoints
    assert endpoint.mounts == (McpMountInfo("plain", "plain", ("signed_in",)),)


def mounting(name: str, *, requires: Requirements) -> Feature:
    mount = McpMount(server=FastMCP(name), namespace=name)
    router = Router(prefix=f"/{name}", requires=requires)
    return Feature(name=name, routers=[router], integrations=[mount])


def test_feature_router_gates_without_mcp_authentication_warn() -> None:
    gated_feature = mounting("files", requires=signed_in)
    open_feature = mounting("help", requires=public)
    application = Application(
        features=[gated_feature, open_feature], integrations=[Mcp()]
    )

    [issue] = application.check(FastAPI()).issues

    assert (issue.code, issue.severity) == ("canon.mcp.W001", "warning")
    assert issue.message == (
        "A router of feature 'files' requires signed_in, but the MCP endpoint "
        "at /mcp has no authentication"
    )
    assert issue.feature_names == ("files",)


@gate()
async def configured(config: Inject[Config]) -> bool:
    return True


def routed(*providers: type[Provider]) -> Application:
    router = Router(namespace="catalog", prefix="/catalog")
    mcp = router.mcp

    @mcp.tool()
    async def play(room: str, catalog: Inject[Catalog], user: Inject[User]) -> str:
        return room

    @mcp.resource("catalog://rooms", requires=configured)
    async def rooms() -> str:
        return "rooms"

    feature = Feature(name="catalog", routers=[router], providers=providers)
    return Application(
        features=[feature],
        router_factory=lambda: Router(requires=signed_in),
        integrations=[Mcp()],
    )


def test_router_operations_name_missing_handler_and_gate_services() -> None:
    composition = routed()

    report = composition.check(FastAPI())

    assert [(issue.code, issue.locations) for issue in report.issues] == [
        (
            "canon.providers.E008",
            ("MCP catalog (tool 'play')", f"{__name__}.Catalog"),
        ),
        (
            "canon.providers.E008",
            ("MCP catalog (resource 'catalog://rooms')", f"{__name__}.Config"),
        ),
    ]
    assert {issue.feature_names for issue in report.issues} == {("catalog",)}
    with pytest.raises(FeatureConfigurationError, match=r"tool 'play'.*Catalog"):
        composition.build(FastAPI())


def test_gated_router_operations_need_no_mcp_authentication() -> None:
    app = routed(CatalogProvider, ConfigProvider).build(FastAPI())

    report = check_app(app)

    assert report.issues == ()
    assert {check.name: check.status for check in report.checks}[
        "providers.mcp:catalog:catalog"
    ] == "passed"


class RoomMissing(Exception):
    pass


class SpeakerOffline(Exception):
    pass


class RegionBlocked(Exception):
    pass


def test_inspection_lists_mcp_operations_with_gates_and_errors() -> None:
    @gate()
    def owner() -> bool:
        return True

    router = Router(
        namespace="sonos.rooms",
        requires=signed_in,
        raises=[Error(error=SpeakerOffline, status=503, code="speaker_offline")],
    )
    mcp: McpRoutes = router.mcp

    @mcp.tool(
        requires=owner,
        raises=[Error(error=RoomMissing, status=404, code="room_missing")],
    )
    async def play(room: str) -> str:
        return room

    @mcp.resource("catalog://rooms")
    async def rooms() -> str:
        return "rooms"

    @mcp.prompt()
    async def suggest() -> str:
        return "Suggest a room"

    blocked = Error(error=RegionBlocked, status=451, code="region_blocked")
    composition = Application(
        features=[sonos(router=router), mounted()],
        router_factory=lambda: Router(raises=[blocked]),
        integrations=[Mcp()],
    )

    feature, plain = inspect_app(composition.build(FastAPI())).features

    assert [
        (operation.feature_name, operation.kind, operation.name, operation.gates)
        for operation in feature.mcp_operations
    ] == [
        ("sonos", "tool", "sonos_rooms_play", ("signed_in", "owner")),
        ("sonos", "resource", "catalog://sonos_rooms/rooms", ("signed_in",)),
        ("sonos", "prompt", "sonos_rooms_suggest", ("signed_in",)),
    ]
    assert [
        (error.code, error.status, error.origin)
        for error in feature.mcp_operations[0].errors
    ] == [
        ("room_missing", 404, "operation"),
        ("forbidden", 403, "operation.requires"),
        ("speaker_offline", 503, "router"),
        ("login_required", 401, "router.requires"),
        ("region_blocked", 451, "composition.router_factory"),
    ]
    assert plain.mcp_operations == ()


def test_inspection_lists_an_ungated_mcp_operation_as_public() -> None:
    missing = Error(error=RoomMissing, status=404, code="room_missing", title="No room")
    router = Router()

    @router.mcp.tool(raises=[missing])
    async def play(room: str) -> str:
        return room

    app = Application(features=[sonos(router=router)], integrations=[Mcp()]).build(
        FastAPI()
    )

    [feature] = inspect_app(app).features
    assert feature.mcp_operations == (
        McpOperationInfo(
            "sonos",
            "tool",
            "play",
            errors=(ErrorInfo("room_missing", None, 404, "operation", "No room"),),
        ),
    )


def test_inspection_lists_route_errors_without_the_gates_of_the_route() -> None:
    @gate()
    def owner() -> bool:
        return True

    missing = Error(error=RoomMissing, status=404, code="room_missing")
    offline = Error(error=SpeakerOffline, status=503, code="speaker_offline")
    router = Router(namespace="rooms")

    @router.get("/rooms/{room}", requires=owner, raises=[missing])
    @router.put("/rooms/{room}", name="replay", raises=[missing, offline])
    @router.mcp.tool()
    async def play(room: str) -> str:
        return room

    app = Application(features=[sonos(router=router)], integrations=[Mcp()]).build(
        FastAPI()
    )

    [tool] = inspect_app(app).features[0].mcp_operations
    assert tool.gates == ()
    assert [(error.code, error.origin) for error in tool.errors] == [
        ("room_missing", "route"),
        ("speaker_offline", "route"),
    ]


def test_failed_provider_graph_marks_each_blocked_transport_check_skipped() -> None:
    class Broken(Provider):
        @provide(scope=Scope.APP)
        def dependency(self, missing: Catalog) -> str:
            return "unused"

    router = catalog_router()

    @router.socket("/messages", name="messages")
    async def messages(message: str) -> str:
        return message

    parent = Router(prefix="/projects", include=[router])
    app = Application(
        prefix="/api",
        features=[sonos(Broken, router=parent), mounted()],
        integrations=[Mcp()],
    )
    report = app.check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.providers.E001"]
    assert not report.complete
    checks = [
        (check.name, check.status)
        for check in report.checks
        if check.name.startswith(("providers.websocket", "providers.mcp"))
    ]
    assert sorted(checks) == [
        ("providers.mcp:sonos:sonos", "skipped"),
        ("providers.websocket:sonos:/api/projects/messages:sonos.messages", "skipped"),
    ]
