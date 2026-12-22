from importlib import import_module
from typing import TYPE_CHECKING

from fastapi_canon.errors import ErrorConfigurationError

from .contracts import AnyError, ErrorCatalog
from .error import Error
from .problem import Problem

if TYPE_CHECKING:
    from .catalog import installed_catalog, registry_scope, resolved_registry
    from .registry import ErrorRegistry
else:

    def __getattr__(name: str) -> object:
        if name == "ErrorRegistry":
            module = "registry"
        elif name in {"installed_catalog", "registry_scope", "resolved_registry"}:
            module = "catalog"
        else:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        value = getattr(import_module(f"{__name__}.{module}"), name)
        globals()[name] = value
        return value


__all__ = [
    "AnyError",
    "Error",
    "ErrorCatalog",
    "ErrorConfigurationError",
    "ErrorRegistry",
    "Problem",
    "installed_catalog",
    "registry_scope",
    "resolved_registry",
]


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
