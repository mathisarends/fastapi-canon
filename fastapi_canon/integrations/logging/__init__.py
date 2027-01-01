from importlib import import_module
from typing import TYPE_CHECKING

from fastapi_canon.logging.config import JobLogging, Redaction, RequestLogging
from fastapi_canon.logging.literals import register_secrets

from .activation import AccessLog, Logging, require_structlog

if TYPE_CHECKING:
    from fastapi_canon.logging.context import log_context

    from .uvicorn import UvicornConfig, uvicorn_config
else:

    def __getattr__(name: str) -> object:
        if name == "log_context":
            module = "fastapi_canon.logging.context"
        elif name in {"UvicornConfig", "uvicorn_config"}:
            module = f"{__name__}.uvicorn"
        else:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        require_structlog()
        value = getattr(import_module(module), name)
        globals()[name] = value
        return value


__all__ = [
    "AccessLog",
    "JobLogging",
    "Logging",
    "Redaction",
    "RequestLogging",
    "UvicornConfig",
    "log_context",
    "register_secrets",
    "uvicorn_config",
]


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
