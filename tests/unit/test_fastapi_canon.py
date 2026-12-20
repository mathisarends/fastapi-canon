from importlib.metadata import metadata

import pytest

import fastapi_canon
from fastapi_canon import websockets

APPLICATION_NAMES = {
    "APIRouteOptions",
    "APIRouter",
    "Background",
    "BackgroundOptions",
    "BinaryBody",
    "Bundle",
    "CanonResponse",
    "ChannelOptions",
    "Composition",
    "Error",
    "ErrorOptions",
    "Feature",
    "Gate",
    "IncludeRouterOptions",
    "Inject",
    "ResponseHeaders",
    "RouteOptions",
    "RouterOptions",
    "Scoped",
    "ServiceScope",
    "WebSocketChannel",
    "__version__",
    "authenticated",
    "check_app",
    "export_contracts",
    "gate",
    "inspect_app",
}


def test_package_declares_mit_license() -> None:
    package = metadata("fastapi-canon")

    assert package["License-Expression"] == "MIT"
    assert "License :: OSI Approved :: MIT License" in package.get_all("Classifier", [])


def test_root_exports_only_application_building_names() -> None:
    assert set(fastapi_canon.__all__) == APPLICATION_NAMES
    assert all(hasattr(fastapi_canon, name) for name in APPLICATION_NAMES)
    assert fastapi_canon.WebSocketChannel is websockets.WebSocketChannel


@pytest.mark.parametrize(
    "name",
    [
        "Workers",
        "RpcChannel",
        "WebSocketPolicy",
        "Socket",
        "WebSocketOptions",
        "Database",
        "ErrorRegistry",
        "CanonRouter",
        "HTTPMethod",
        "CheckReport",
    ],
)
def test_root_does_not_resolve_moved_names(name: str) -> None:
    assert not hasattr(fastapi_canon, name)
