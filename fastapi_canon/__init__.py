from typing import TYPE_CHECKING

from ._version import __version__
from .composition import (
    APIRouter,
    ChannelOptions,
    Composition,
    ErrorOptions,
    Feature,
    Scoped,
    ServiceScope,
    Workers,
    check_app,
    inspect_app,
)
from .contracts import export_contracts
from .error import Error
from .response import CanonResponse, ResponseHeaders
from .routing import (
    APIRouteOptions,
    BinaryBody,
    Gate,
    IncludeRouterOptions,
    Inject,
    RouteOptions,
    RouterOptions,
    authenticated,
    gate,
)

if TYPE_CHECKING:
    from .websockets import WebSocketChannel, WebSocketPolicy
else:

    def __getattr__(name: str) -> object:
        if name in {"WebSocketChannel", "WebSocketPolicy"}:
            from . import websockets

            return getattr(websockets, name)
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "APIRouteOptions",
    "APIRouter",
    "BinaryBody",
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
    "WebSocketPolicy",
    "Workers",
    "__version__",
    "authenticated",
    "check_app",
    "export_contracts",
    "gate",
    "inspect_app",
]
