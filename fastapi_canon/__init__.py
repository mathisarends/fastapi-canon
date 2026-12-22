from importlib import import_module
from typing import TYPE_CHECKING

from ._version import __version__

if TYPE_CHECKING:
    from .composition import (
        Background,
        BackgroundOptions,
        Bundle,
        Composition,
        ErrorHandler,
        ErrorOptions,
        Feature,
        OuterMiddleware,
        Router,
        Scoped,
        ServiceScope,
        WebSocketOptions,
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
    from .service import Service
    from .websockets import WebSocket, WebSocketNamespace
else:

    def __getattr__(name: str) -> object:
        if name not in __all__:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        if name in {"WebSocket", "WebSocketNamespace"}:
            from . import websockets

            return getattr(websockets, name)
        if name == "export_contracts":
            module = "contracts"
        elif name == "Service":
            module = "service"
        elif name == "Error":
            module = "error"
        elif name in {"CanonResponse", "ResponseHeaders"}:
            module = "response"
        elif name in {
            "APIRouteOptions",
            "BinaryBody",
            "Gate",
            "IncludeRouterOptions",
            "Inject",
            "RouteOptions",
            "RouterOptions",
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
    "APIRouteOptions",
    "Background",
    "BackgroundOptions",
    "BinaryBody",
    "Bundle",
    "CanonResponse",
    "Composition",
    "Error",
    "ErrorHandler",
    "ErrorOptions",
    "Feature",
    "Gate",
    "IncludeRouterOptions",
    "Inject",
    "OuterMiddleware",
    "ResponseHeaders",
    "RouteOptions",
    "Router",
    "RouterOptions",
    "Scoped",
    "Service",
    "ServiceScope",
    "WebSocket",
    "WebSocketNamespace",
    "WebSocketOptions",
    "__version__",
    "authenticated",
    "check_app",
    "export_contracts",
    "gate",
    "inspect_app",
]


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
