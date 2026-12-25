from importlib import import_module
from typing import TYPE_CHECKING

from .config import Logging, Redaction, RequestLogging
from .literals import register_secrets

if TYPE_CHECKING:
    from .runtime import activate_logging
    from .uvicorn import UvicornConfig, uvicorn_config
else:

    def __getattr__(name: str) -> object:
        if name not in __all__:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        module = "runtime" if name == "activate_logging" else "uvicorn"
        value = getattr(import_module(f"{__name__}.{module}"), name)
        globals()[name] = value
        return value


__all__ = [
    "Logging",
    "Redaction",
    "RequestLogging",
    "UvicornConfig",
    "activate_logging",
    "register_secrets",
    "uvicorn_config",
]


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
