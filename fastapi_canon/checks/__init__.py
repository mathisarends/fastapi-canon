from importlib import import_module
from typing import TYPE_CHECKING

from .configuration import (
    ApplicationConfig,
    GatePolicy,
    load_applications,
    load_database_target,
    load_settings_export,
)
from .source import SourceIndex

if TYPE_CHECKING:
    from .components import Component, read_components
    from .contracts import CheckContracts, ContractReport, analyze_error_contracts
else:

    def __getattr__(name: str) -> object:
        if name not in __all__:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        module = (
            "components" if name in {"Component", "read_components"} else "contracts"
        )
        value = getattr(import_module(f"{__name__}.{module}"), name)
        globals()[name] = value
        return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "ApplicationConfig",
    "CheckContracts",
    "Component",
    "ContractReport",
    "GatePolicy",
    "SourceIndex",
    "analyze_error_contracts",
    "load_applications",
    "load_database_target",
    "load_settings_export",
    "read_components",
]
