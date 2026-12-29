# smelt: ignore-next[api/foreign-reexport] -- the composition layer assembles routers
from fastapi_canon.routing.api_router import Router

from .application import Composition
from .background import Background, Worker
from .background_shutdown import Shutdown
from .bundle import Bundle
from .feature import ErrorOptions, Feature
from .leadership import Lost
from .reports import check_app, inspect_app
from .runtime import process_logging, server_logging, worker_app
from .scopes import Scoped, request_scope

__all__ = [
    "Background",
    "Bundle",
    "Composition",
    "ErrorOptions",
    "Feature",
    "Lost",
    "Router",
    "Scoped",
    "Shutdown",
    "Worker",
    "check_app",
    "inspect_app",
    "process_logging",
    "request_scope",
    "server_logging",
    "worker_app",
]
