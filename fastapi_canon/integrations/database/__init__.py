from importlib import import_module
from typing import TYPE_CHECKING, Any

from .errors import DatabaseStateError, MigrationError, SchemaCleanupError

if TYPE_CHECKING:
    from .commands import run_migrations
    from .database import Database, InstalledDatabase, installed_database
    from .locks import AcquireTransactionLock
    from .migrations import AlembicMigrations, run_alembic_environment

__all__ = [
    "AcquireTransactionLock",
    "AlembicMigrations",
    "Database",
    "DatabaseStateError",
    "InstalledDatabase",
    "MigrationError",
    "SchemaCleanupError",
    "installed_database",
    "run_alembic_environment",
    "run_migrations",
]


def __getattr__(name: str) -> Any:
    if name in {"Database", "InstalledDatabase", "installed_database"}:
        return getattr(import_module(f"{__name__}.database"), name)
    if name == "run_migrations":
        return import_module(f"{__name__}.commands").run_migrations
    if name == "AcquireTransactionLock":
        return import_module(f"{__name__}.locks").AcquireTransactionLock
    if name in {"AlembicMigrations", "run_alembic_environment"}:
        return getattr(import_module(f"{__name__}.migrations"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
