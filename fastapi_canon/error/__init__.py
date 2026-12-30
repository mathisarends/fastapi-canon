from importlib import import_module
from typing import TYPE_CHECKING

from .contracts import AnyError, ErrorCatalog
from .error import (
    Conflict,
    ErrorDeclaration,
    Forbidden,
    InvalidArgument,
    NotFound,
    RateLimited,
    Unauthenticated,
    Unavailable,
)
from .problem import Problem

if TYPE_CHECKING:
    from .catalog import installed_catalog
else:

    def __getattr__(name: str) -> object:
        if name != "installed_catalog":
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        value = import_module(f"{__name__}.catalog").installed_catalog
        globals()[name] = value
        return value


__all__ = [
    "AnyError",
    "Conflict",
    "ErrorCatalog",
    "ErrorDeclaration",
    "Forbidden",
    "InvalidArgument",
    "NotFound",
    "Problem",
    "RateLimited",
    "Unauthenticated",
    "Unavailable",
    "installed_catalog",
]


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
