# smelt: ignore-next[api/foreign-reexport] -- the composition layer assembles routers
from fastapi_canon.routing.api_router import Router, WebSocketOptions

from .application import Composition
from .background import Background, BackgroundOptions
from .bundle import Bundle
from .errors import ErrorHandler
from .feature import ErrorOptions, Feature
from .middleware import OuterMiddleware
from .runtime import check_app, inspect_app
from .scopes import Scoped, ServiceScope

__all__ = [
    "Background",
    "BackgroundOptions",
    "Bundle",
    "Composition",
    "ErrorHandler",
    "ErrorOptions",
    "Feature",
    "OuterMiddleware",
    "Router",
    "Scoped",
    "ServiceScope",
    "WebSocketOptions",
    "check_app",
    "inspect_app",
]
