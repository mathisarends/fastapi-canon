# smelt: ignore-next[api/foreign-reexport] -- the composition layer assembles routers
from fastapi_canon.routing.api_router import Router

from .application import Application
from .background import Background, Lease, Lost, Shutdown
from .bundle import Bundle
from .feature import ErrorOptions, Feature
from .reports import check_app, inspect_app, installed_components
from .runtime import server_logging
from .scopes import Scoped, request_scope
from .worker import Worker, WorkerProcess, open_worker

__all__ = [
    "Application",
    "Background",
    "Bundle",
    "ErrorOptions",
    "Feature",
    "Lease",
    "Lost",
    "Router",
    "Scoped",
    "Shutdown",
    "Worker",
    "WorkerProcess",
    "check_app",
    "inspect_app",
    "installed_components",
    "open_worker",
    "request_scope",
    "server_logging",
]
