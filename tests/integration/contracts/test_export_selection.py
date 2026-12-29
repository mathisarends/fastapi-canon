from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from fastapi_canon import (
    Bundle,
    Composition,
    Feature,
    Router,
    WebSocket,
    export_contracts,
    public as public_access,
)
from fastapi_canon.contracts import ContractSelection
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.websockets.errors import ProtocolDefinitionError


@pytest.mark.parametrize(
    ("second_name", "second_version", "conflict"),
    [
        ("control", 1, "Ambiguous WebSocket connection"),
        ("other", 2, "different contract versions"),
    ],
)
def test_feature_selection_precedes_websocket_contract_validation(
    second_name: str, second_version: int, conflict: str
) -> None:
    first = _websocket_feature("browser", "/v1/ws", endpoint="control")
    second = _websocket_feature(
        "session", "/v2/ws", endpoint=second_name, version=second_version
    )
    app = Composition(
        features=(first, second),
        router_factory=lambda: APIRouter(prefix="/api"),
    ).build(FastAPI())

    with pytest.raises(ProtocolDefinitionError, match=conflict):
        export_contracts(app, kinds=("openrpc",))

    first_contract = export_contracts(
        app,
        kinds=("openrpc",),
        selection=ContractSelection(features=(first,)),
    ).openrpc
    second_contract = export_contracts(
        app,
        kinds=("openrpc",),
        selection=ContractSelection(features=(second,)),
    ).openrpc

    assert first_contract is not None
    assert second_contract is not None
    assert first_contract["servers"][0]["url"] == "{baseUrl}/api/v1/ws"
    assert second_contract["servers"][0]["url"] == "{baseUrl}/api/v2/ws"
    assert [method["name"] for method in first_contract["methods"]] == ["control.ping"]
    assert [method["name"] for method in second_contract["methods"]] == ["control.ping"]


def test_feature_selection_preserves_http_methods_schema_closure_and_app_cache() -> (
    None
):
    class Child(BaseModel):
        value: int

    class Selected(BaseModel):
        child: Child

    class Other(BaseModel):
        secret: str

    public = APIRouter(prefix="/items")
    private = APIRouter(prefix="/items")

    @public.get("")
    async def read() -> Selected:
        return Selected(child=Child(value=1))

    @private.post("")
    async def write() -> Other:
        return Other(secret="private")

    feature = Feature(name="public", routers=(public,))
    app = Composition(
        features=(feature, Feature(name="private", routers=(private,))),
    ).build(FastAPI())
    before = deepcopy(app.openapi())

    @public.get("/late")
    async def late() -> str:
        return "late"

    exported = export_contracts(
        app,
        kinds=("openapi",),
        selection=ContractSelection(features=(feature,)),
    ).openapi

    assert exported is not None
    assert set(exported["paths"]) == {"/items"}
    assert set(exported["paths"]["/items"]) == {"get"}
    assert set(exported["components"]["schemas"]) == {
        "Child",
        "Selected",
        "InternalServerProblem",
    }
    assert app.openapi() == before
    with TestClient(app) as client:
        assert client.get("/items").json() == {"child": {"value": 1}}
        assert client.post("/items").json() == {"secret": "private"}


def test_openapi_selection_keeps_only_tags_and_components_it_uses() -> None:
    public = APIRouter(tags=["public"])
    private = APIRouter(tags=["private"])

    @public.get("/public")
    async def read() -> str:
        return "public"

    @private.get("/private")
    async def hidden() -> str:
        return "private"

    selected = Feature(name="public", routers=(public,))
    websocket = _websocket_feature("browser", "/ws", endpoint="control")
    app = Composition(
        features=(selected, Feature(name="private", routers=(private,)), websocket),
    ).build(FastAPI(openapi_tags=[{"name": "public"}, {"name": "private"}]))

    def openapi(feature: Feature) -> dict[str, Any]:
        document = export_contracts(
            app,
            kinds=("openapi", "openrpc"),
            selection=ContractSelection(features=(feature,)),
        ).openapi
        assert document is not None
        return document

    http = openapi(selected)
    websocket_only = openapi(websocket)

    assert http["tags"] == [{"name": "public"}]
    assert websocket_only["paths"] == {}
    assert "tags" not in websocket_only
    assert "components" not in websocket_only


def test_bundle_selection_tracks_the_installation_when_mounts_share_a_feature() -> None:
    feature = _websocket_feature("browser", "/ws", endpoint="control")
    first = Bundle(name="tools", features=[feature])
    second = Bundle(name="tools", features=[feature])
    app = FastAPI()
    app.mount("/v1", Composition(bundles=[first]).build(FastAPI()))
    app.mount("/v2", Composition(bundles=[second]).build(FastAPI()))
    document = export_contracts(
        app, selection=ContractSelection(bundles=(first,))
    ).openrpc
    assert document is not None
    assert document["servers"][0]["url"] == "{baseUrl}/v1/ws"
    with pytest.raises(FeatureConfigurationError, match="Ambiguous bundle name"):
        export_contracts(app, selection=ContractSelection(bundles=("tools",)))


def test_installation_identity_includes_bundle_ownership() -> None:
    feature = Feature(name="reports")
    bundle = Bundle(name="analytics", features=[feature])
    app = Composition(bundles=[bundle]).build(FastAPI())
    with pytest.raises(FeatureConfigurationError, match="different composition"):
        Composition(features=[feature]).build(app)


def test_bundle_and_feature_contracts_combine_before_path_filtering() -> None:
    router = APIRouter()

    @router.get("/orders")
    async def orders() -> str:
        return "orders"

    @router.get("/prices")
    async def prices() -> str:
        return "prices"

    sales = Bundle(name="sales", features=[Feature(name="store", routers=[router])])
    websocket = _websocket_feature("browser", "/ws", endpoint="control")
    app = Composition(bundles=[sales], features=[websocket]).build(FastAPI())
    selection = ContractSelection(
        bundles=(sales,), features=(websocket,), paths=("/orders", "/ws")
    )
    contracts = export_contracts(app, selection=selection)
    assert contracts.openapi is not None
    assert set(contracts.openapi["paths"]) == {"/orders"}
    assert contracts.openrpc is not None
    assert [method["name"] for method in contracts.openrpc["methods"]] == [
        "control.ping"
    ]


def test_feature_references_select_all_mounts_and_paths_narrow_the_occurrence() -> None:
    feature = _websocket_feature("browser", "/ws", endpoint="control")
    child = Composition(features=(feature,)).build(FastAPI())
    parent = FastAPI()
    parent.mount("/v1", child)
    parent.mount("/v2", child)

    with pytest.raises(ProtocolDefinitionError, match="'/v1/ws' and '/v2/ws'"):
        export_contracts(
            parent,
            kinds=("openrpc",),
            selection=ContractSelection(features=(feature,)),
        )

    document = export_contracts(
        parent,
        kinds=("openrpc",),
        selection=ContractSelection(features=(feature,), paths=("/v2/ws",)),
    ).openrpc

    assert document is not None
    assert document["servers"][0]["url"] == "{baseUrl}/v2/ws"


def test_path_selection_supports_applications_without_composition() -> None:
    feature = _websocket_feature("browser", "/ws", endpoint="control")
    app = FastAPI()
    app.include_router(feature.routers[0], prefix="/api")

    document = export_contracts(
        app,
        kinds=("openrpc",),
        selection=ContractSelection(paths=("/api/ws",)),
    ).openrpc

    assert document is not None
    assert document["servers"][0]["url"] == "{baseUrl}/api/ws"


@pytest.mark.parametrize("name", ["browser", "foreign"])
def test_uninstalled_feature_objects_are_rejected_even_with_the_same_name(
    name: str,
) -> None:
    installed = _websocket_feature("browser", "/ws", endpoint="control")
    app = Composition(features=(installed,)).build(FastAPI())
    foreign = Feature(name=name, routers=installed.routers)

    with pytest.raises(ConfigurationError, match="exact Feature instances"):
        export_contracts(
            app,
            kinds=("openrpc",),
            selection=ContractSelection(features=(foreign,)),
        )


@pytest.mark.parametrize("path", ["/missing", "/ws"])
def test_selection_rejects_unknown_paths_and_empty_intersections(path: str) -> None:
    http = Feature(name="http")
    websocket = _websocket_feature("browser", "/ws", endpoint="control")
    app = Composition(features=(http, websocket)).build(FastAPI())

    with pytest.raises(ConfigurationError, match=r"[Nn]o .*routes"):
        export_contracts(
            app,
            kinds=("openrpc",),
            selection=ContractSelection(features=(http,), paths=(path,)),
        )


def test_openapi_selection_retains_mounted_application_boundaries() -> None:
    child = FastAPI()

    @child.get("/health")
    async def health() -> str:
        return "ok"

    parent = FastAPI()
    parent.mount("/backend", child)

    with pytest.raises(ConfigurationError, match="separate OpenAPI documents"):
        export_contracts(
            parent,
            kinds=("openapi",),
            selection=ContractSelection(paths=("/backend/health",)),
        )


@pytest.mark.parametrize(
    ("router_factory", "prefix"),
    [(None, ""), (lambda: APIRouter(prefix="/api"), "/api")],
)
def test_feature_routers_with_mounts_keep_route_ownership(
    router_factory: Callable[[], APIRouter] | None, prefix: str
) -> None:
    assets = APIRouter()

    @assets.get("/assets")
    async def list_assets() -> str:
        return "assets"

    assets.mount("/static", Starlette(routes=[Route("/file", _plain_text)]))
    reports = APIRouter()

    @reports.get("/reports")
    async def list_reports() -> str:
        return "reports"

    first = Feature(name="assets", routers=(assets,))
    second = Feature(name="reports", routers=(reports,))
    app = Composition(features=(first, second), router_factory=router_factory).build(
        FastAPI()
    )

    def selected_paths(feature: Feature) -> list[str]:
        document = export_contracts(
            app,
            kinds=("openapi",),
            selection=ContractSelection(features=(feature,)),
        ).openapi
        assert document is not None
        return list(document["paths"])

    assert selected_paths(first) == [f"{prefix}/assets"]
    assert selected_paths(second) == [f"{prefix}/reports"]


def test_openapi_selection_preserves_discriminator_mapping_schema_references() -> None:
    class Animal(BaseModel):
        kind: str

    app = FastAPI()

    @app.get("/animal")
    async def animal() -> Animal:
        return Animal(kind="cat")

    schemas = app.openapi()["components"]["schemas"]
    schemas["Animal"]["discriminator"] = {
        "propertyName": "kind",
        "mapping": {"cat": "#/components/schemas/Cat"},
    }
    schemas["Cat"] = {
        "allOf": [{"$ref": "#/components/schemas/Animal"}],
        "type": "object",
        "properties": {"kind": {"const": "cat"}},
    }
    schemas["Unused"] = {"type": "string"}

    document = export_contracts(
        app,
        kinds=("openapi",),
        selection=ContractSelection(paths=("/animal",)),
    ).openapi

    assert document is not None
    assert set(document["components"]["schemas"]) == {"Animal", "Cat"}
    assert document["components"]["schemas"]["Cat"] == schemas["Cat"]


def _websocket_feature(
    name: str, path: str, *, endpoint: str, version: int = 1
) -> Feature:
    control = Router(
        namespace="control",
        websocket=WebSocket(
            path, requires=public_access, name=endpoint, version=version
        ),
    )

    @control.ws.method(requires=public_access)
    async def ping() -> str:
        return "pong"

    return Feature(name=name, routers=(control,))


async def _plain_text(request: Request) -> PlainTextResponse:
    return PlainTextResponse("file")
