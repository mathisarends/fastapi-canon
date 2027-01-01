from contextlib import AbstractContextManager
from dataclasses import dataclass
from importlib.util import find_spec

from fastapi_canon.errors import MissingDependencyError
from fastapi_canon.integrations.base import LoggingIntegration
from fastapi_canon.logging.config import LoggingConfig
from fastapi_canon.service import Service


def require_structlog() -> None:
    if find_spec("structlog") is None:
        raise MissingDependencyError(
            "Install fastapi-canon[logging] for structured logging", name="structlog"
        )


class AccessLog(LoggingIntegration):
    __slots__ = ()


@dataclass(frozen=True, slots=True, init=False)
class Logging(LoggingConfig, LoggingIntegration):
    def __post_init__(self) -> None:
        LoggingConfig.__post_init__(self)
        require_structlog()

    def activate(self, service: str | Service) -> AbstractContextManager[None]:
        from fastapi_canon.logging.runtime import activated  # noqa: PLC0415 -- load logging parts only when used

        return activated(self, service)
