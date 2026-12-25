from importlib import import_module
from typing import TYPE_CHECKING

from ._version import __version__

if TYPE_CHECKING:
    from .composition import (
        Background,
        BackgroundOptions,
        Bundle,
        Composition,
        ErrorOptions,
        Feature,
        Router,
        Scoped,
        ServiceScope,
        check_app,
        inspect_app,
    )
    from .contracts.export import export_contracts
    from .error.error import Error
    from .response import CanonResponse, ResponseHeaders
    from .routing import (
        APIRouteKwargs,
        BinaryBody,
        Gate,
        IncludeRouterKwargs,
        Inject,
        RouteKwargs,
        authenticated,
        gate,
    )
    from .routing.websocket_router import RouterKwargs
    from .service import Service
    from .websocket_kwargs import SocketRouteKwargs, StreamRouteKwargs, WebSocketKwargs
    from .websockets.websocket import WebSocket
else:

    def __getattr__(name: str) -> object:
        if name not in __all__:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        if name == "WebSocket":
            module = "websockets.websocket"
        elif name == "RouterKwargs":
            module = "routing.websocket_router"
        elif name in {"SocketRouteKwargs", "StreamRouteKwargs", "WebSocketKwargs"}:
            module = "websocket_kwargs"
        elif name == "export_contracts":
            module = "contracts.export"
        elif name == "Service":
            module = "service"
        elif name == "Error":
            module = "error.error"
        elif name in {"CanonResponse", "ResponseHeaders"}:
            module = "response"
        elif name in {
            "APIRouteKwargs",
            "BinaryBody",
            "Gate",
            "IncludeRouterKwargs",
            "Inject",
            "RouteKwargs",
            "authenticated",
            "gate",
        }:
            module = "routing"
        else:
            module = "composition"
        value = getattr(import_module(f"{__name__}.{module}"), name)
        globals()[name] = value
        return value


__all__ = [
    "APIRouteKwargs",
    "Background",
    "BackgroundOptions",
    "BinaryBody",
    "Bundle",
    "CanonResponse",
    "Composition",
    "Error",
    "ErrorOptions",
    "Feature",
    "Gate",
    "IncludeRouterKwargs",
    "Inject",
    "ResponseHeaders",
    "RouteKwargs",
    "Router",
    "RouterKwargs",
    "Scoped",
    "Service",
    "ServiceScope",
    "SocketRouteKwargs",
    "StreamRouteKwargs",
    "WebSocket",
    "WebSocketKwargs",
    "__version__",
    "authenticated",
    "check_app",
    "export_contracts",
    "gate",
    "inspect_app",
]


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
