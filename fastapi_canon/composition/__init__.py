# smelt: ignore-next[api/foreign-reexport] -- the composition layer assembles routers
from fastapi_canon.routing.api_router import Router

from .application import Composition
from .background import Background, Lease, Lost, Shutdown, Worker
from .bundle import Bundle
from .feature import ErrorOptions, Feature
from .reports import check_app, inspect_app, installed_components
from .runtime import process_logging, server_logging, worker_app
from .scopes import Scoped, request_scope

__all__ = [
    "Background",
    "Bundle",
    "Composition",
    "ErrorOptions",
    "Feature",
    "Lease",
    "Lost",
    "Router",
    "Scoped",
    "Shutdown",
    "Worker",
    "check_app",
    "inspect_app",
    "installed_components",
    "process_logging",
    "request_scope",
    "server_logging",
    "worker_app",
]
