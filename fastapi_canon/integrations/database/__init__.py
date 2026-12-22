from importlib import import_module
from typing import TYPE_CHECKING, Any

from .errors import DatabaseStateError, MigrationError, SchemaCleanupError

if TYPE_CHECKING:
    from .database import Database
    from .locks import AcquireTransactionLock
    from .migrations import AlembicMigrations, run_alembic_environment

__all__ = [
    "AcquireTransactionLock",
    "AlembicMigrations",
    "Database",
    "DatabaseStateError",
    "MigrationError",
    "SchemaCleanupError",
    "run_alembic_environment",
]


def __getattr__(name: str) -> Any:
    if name == "Database":
        return getattr(import_module(f"{__name__}.database"), name)
    if name == "AcquireTransactionLock":
        return import_module(f"{__name__}.locks").AcquireTransactionLock
    if name in {"AlembicMigrations", "run_alembic_environment"}:
        return getattr(import_module(f"{__name__}.migrations"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
