from importlib import import_module
from typing import TYPE_CHECKING, Any

from fastapi_canon.errors import MissingDependencyError

from .errors import DatabaseStateError, SchemaCleanupError

if TYPE_CHECKING:
    from .database import Database, Tables
    from .locks import AcquireTransactionLock

__all__ = [
    "AcquireTransactionLock",
    "Database",
    "DatabaseStateError",
    "SchemaCleanupError",
    "Tables",
]


def __getattr__(name: str) -> Any:
    if name in {"AcquireTransactionLock", "Database", "Tables"}:
        module = "locks" if name == "AcquireTransactionLock" else "database"
        try:
            return getattr(import_module(f"{__name__}.{module}"), name)
        except ModuleNotFoundError as error:
            if error.name != "sqlalchemy":
                raise
            raise MissingDependencyError(
                f"Install fastapi-canon[database] to use {name}", name=error.name
            ) from error
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
