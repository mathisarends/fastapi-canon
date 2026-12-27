from importlib import import_module
from typing import TYPE_CHECKING, Any

from .errors import DatabaseStateError, SchemaCleanupError

if TYPE_CHECKING:
    from .locks import AcquireTransactionLock

__all__ = [
    "AcquireTransactionLock",
    "DatabaseStateError",
    "SchemaCleanupError",
]


def __getattr__(name: str) -> Any:
    if name == "AcquireTransactionLock":
        return import_module(f"{__name__}.locks").AcquireTransactionLock
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
