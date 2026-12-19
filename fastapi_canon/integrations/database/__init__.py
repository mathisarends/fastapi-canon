from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .database import Database, Tables
    from .locks import AcquireTransactionLock
    from .migrations import AlembicMigrations, run_alembic_environment
    from .outbox import Outbox

__all__ = [
    "AcquireTransactionLock",
    "AlembicMigrations",
    "Database",
    "Outbox",
    "Tables",
    "run_alembic_environment",
]


def __getattr__(name: str) -> Any:
    if name in {"Database", "Tables"}:
        return getattr(import_module(f"{__name__}.database"), name)
    if name == "AcquireTransactionLock":
        return import_module(f"{__name__}.locks").AcquireTransactionLock
    if name == "Outbox":
        return import_module(f"{__name__}.outbox").Outbox
    if name in {"AlembicMigrations", "run_alembic_environment"}:
        return getattr(import_module(f"{__name__}.migrations"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
