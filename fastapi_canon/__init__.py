from importlib import import_module
from typing import TYPE_CHECKING

from ._version import __version__

if TYPE_CHECKING:
    # smelt: ignore[architecture/forbidden-layer-dependency] -- the facade re-exports it
    from .composition import (
        Application,
        Background,
        ErrorOptions,
        Feature,
        Lease,
        Lost,
        Router,
        Scoped,
        Shutdown,
        Worker,
        check_app,
        inspect_app,
    )

    # smelt: ignore[architecture/forbidden-layer-dependency] -- the facade re-exports it
    from .contracts.export import export_contracts
    from .error.error import Error
    from .references import ref
    from .response import CanonResponse, ResponseHeaders
    from .routing import (
        ApiKeyHeader,
        Bearer,
        BinaryBody,
        CookieAuth,
        Gate,
        Inject,
        authenticated,
        gate,
        permission,
        public,
    )
    from .service import Service
    from .sse.events import Event
    from .websockets.websocket import WebSocket
else:

    def __getattr__(name: str) -> object:
        if name not in __all__:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        if name == "WebSocket":
            module = "websockets.websocket"
        elif name == "export_contracts":
            module = "contracts.export"
        elif name == "Service":
            module = "service"
        elif name == "ref":
            module = "references"
        elif name == "Event":
            module = "sse.events"
        elif name == "Error":
            module = "error.error"
        elif name in {"CanonResponse", "ResponseHeaders"}:
            module = "response"
        elif name in {
            "ApiKeyHeader",
            "Bearer",
            "BinaryBody",
            "CookieAuth",
            "Gate",
            "Inject",
            "authenticated",
            "gate",
            "permission",
            "public",
        }:
            module = "routing"
        else:
            module = "composition"
        value = getattr(import_module(f"{__name__}.{module}"), name)
        globals()[name] = value
        return value


__all__ = [
    "ApiKeyHeader",
    "Application",
    "Background",
    "Bearer",
    "BinaryBody",
    "CanonResponse",
    "CookieAuth",
    "Error",
    "ErrorOptions",
    "Event",
    "Feature",
    "Gate",
    "Inject",
    "Lease",
    "Lost",
    "ResponseHeaders",
    "Router",
    "Scoped",
    "Service",
    "Shutdown",
    "WebSocket",
    "Worker",
    "__version__",
    "authenticated",
    "check_app",
    "export_contracts",
    "gate",
    "inspect_app",
    "permission",
    "public",
    "ref",
]


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
