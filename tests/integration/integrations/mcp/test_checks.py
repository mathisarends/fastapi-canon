import pytest
from dishka import Provider, Scope, provide
from fastapi import FastAPI
from fastmcp import FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Inject,
    Router,
    authenticated,
    check_app,
    gate,
    inspect_app,
)
from fastapi_canon.diagnostics import MountInfo
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.mcp import Mcp, McpMount, McpServer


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


@authenticated(error=Error(error=LoginRequired, status=401, code="login_required"))
async def signed_in() -> User:
    return User()


def catalog_server() -> McpServer:
    server = McpServer("Catalog")

    @server.tool
    async def play(room: str, catalog: Inject[Catalog], config: Inject[Config]) -> str:
        return room

    @server.resource("catalog://rooms")
    async def rooms(catalog: Inject[Catalog]) -> str:
        return "rooms"

    @server.prompt
    async def suggest(catalog: Inject[Catalog]) -> str:
        return "Suggest a room"

    return server


def sonos(*providers: type[Provider], server: FastMCP | None = None) -> Feature:
    mount = McpMount(server=server or catalog_server(), namespace="sonos")
    return Feature(name="sonos", providers=providers, mcp=[mount])


def test_tool_without_a_provider_fails_before_startup() -> None:
    composition = Composition(features=[sonos(CatalogProvider)], mcp=Mcp())

    report = composition.check(FastAPI())

    [issue] = report.issues
    assert issue.code == "canon.providers.E008"
    assert issue.feature_names == ("sonos",)
    assert issue.locations == ("MCP sonos (tool 'play')", f"{__name__}.Config")
    assert {check.name: check.status for check in report.checks}[
        "mcp.dependencies:sonos:sonos"
    ] == "failed"
    with pytest.raises(FeatureConfigurationError, match=r"tool 'play'.*Config"):
        composition.build(FastAPI())


def test_missing_resource_and_prompt_services_are_named() -> None:
    report = Composition(features=[sonos(ConfigProvider)], mcp=Mcp()).check(FastAPI())

    assert [issue.locations[0] for issue in report.issues] == [
        "MCP sonos (tool 'play')",
        "MCP sonos (resource 'catalog://rooms')",
        "MCP sonos (prompt 'suggest')",
    ]


def test_complete_app_passes_the_dependency_check() -> None:
    feature = sonos(CatalogProvider, ConfigProvider)
    app = Composition(features=[feature], mcp=Mcp()).build(FastAPI())

    report = check_app(app)

    assert report.issues == ()
    assert report.complete
    assert {check.name: check.status for check in report.checks}[
        "mcp.dependencies:sonos:sonos"
    ] == "passed"


def test_plain_fastmcp_mount_is_reported_as_skipped() -> None:
    feature = sonos(server=FastMCP("Plain"))

    report = Composition(features=[feature], mcp=Mcp()).check(FastAPI())

    assert not report.has_errors
    assert not report.complete
    assert {check.name: check.status for check in report.checks}[
        "mcp.dependencies:sonos:sonos"
    ] == "skipped"


def test_servers_mounted_inside_a_feature_server_are_checked() -> None:
    server = McpServer("House")
    server.mount(catalog_server(), namespace="music")
    server.mount(FastMCP("Plain"), namespace="lights")
    feature = sonos(CatalogProvider, server=server)

    report = Composition(features=[feature], mcp=Mcp()).check(FastAPI())

    [issue] = report.issues
    assert issue.locations[0] == "MCP sonos_music (tool 'play')"
    assert {
        check.name: check.status
        for check in report.checks
        if check.name.startswith("mcp.")
    } == {
        "mcp.dependencies:sonos:sonos": "passed",
        "mcp.dependencies:sonos:sonos_music": "failed",
        "mcp.dependencies:sonos:sonos_lights": "skipped",
    }


def test_removed_tool_is_not_checked() -> None:
    server = catalog_server()
    server.local_provider.remove_tool("play")

    report = Composition(
        features=[sonos(CatalogProvider, server=server)], mcp=Mcp()
    ).check(FastAPI())

    assert report.issues == ()
    assert report.complete


def test_child_without_a_namespace_shares_the_check_of_its_parent() -> None:
    server = McpServer("House")
    server.mount(catalog_server())
    feature = sonos(CatalogProvider, server=server)

    report = Composition(features=[feature], mcp=Mcp()).check(FastAPI())

    assert [
        (check.name, check.status)
        for check in report.checks
        if check.name.startswith("mcp.")
    ] == [("mcp.dependencies:sonos:sonos", "failed")]


def test_broad_exceptions_in_mcp_errors_warn_once() -> None:
    shared = Error(error=ValueError, status=422, code="invalid_input", detail=str)
    missing = Error(error=KeyError, status=404, code="missing_key")
    server = McpServer("House", raises=[shared])

    @server.tool(raises=[missing])
    async def lights(room: str) -> str:
        return room

    @server.tool
    async def heating(room: str) -> str:
        return room

    report = Composition(features=[sonos(server=server)], mcp=Mcp()).check(FastAPI())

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


def gated(mcp: Mcp, *, requires: object = signed_in) -> Composition:
    return Composition(
        features=[sonos(CatalogProvider, ConfigProvider)],
        router_factory=lambda: Router(requires=requires),  # type: ignore[arg-type]  # Empty requirements under test.
        mcp=mcp,
    )


def test_root_gates_without_mcp_authentication_warn() -> None:
    app = gated(Mcp()).build(FastAPI())

    report = check_app(app)

    [issue] = report.issues
    assert (issue.code, issue.severity) == ("canon.mcp.W001", "warning")
    assert issue.message == (
        "The root router requires signed_in, but the MCP mount at /mcp "
        "has no authentication"
    )
    assert issue.hint == "Pass Mcp(auth=...) or Mcp(auth_factory=...)."
    assert issue.feature_names == ("sonos",)
    assert inspect_app(app).mounts == (MountInfo("mcp", "/mcp", authenticated=False),)


def test_mcp_authentication_clears_the_warning() -> None:
    verifier = StaticTokenVerifier(tokens={"secret": {"client_id": "agent"}})
    app = gated(Mcp(auth=verifier, path="/agent")).build(FastAPI())

    assert check_app(app).issues == ()
    assert inspect_app(app).mounts == (MountInfo("mcp", "/agent", authenticated=True),)


def test_mcp_authentication_factory_clears_the_warning() -> None:
    verifier = StaticTokenVerifier(tokens={"secret": {"client_id": "agent"}})
    composition = gated(Mcp(auth_factory=lambda container: verifier))

    assert composition.check(FastAPI()).issues == ()


def test_root_router_without_gates_does_not_warn() -> None:
    assert gated(Mcp(), requires=()).check(FastAPI()).issues == ()


@gate
async def configured(config: Inject[Config]) -> bool:
    return True


def routed(*providers: type[Provider]) -> Composition:
    router = Router(namespace="catalog", prefix="/catalog")
    mcp = router.mcp

    @mcp.tool
    async def play(room: str, catalog: Inject[Catalog], user: Inject[User]) -> str:
        return room

    @mcp.resource("catalog://rooms", requires=configured)
    async def rooms() -> str:
        return "rooms"

    feature = Feature(name="catalog", routers=[router], providers=providers)
    return Composition(
        features=[feature],
        router_factory=lambda: Router(requires=signed_in),
        mcp=Mcp(),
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
        "mcp.dependencies:catalog:catalog"
    ] == "passed"
