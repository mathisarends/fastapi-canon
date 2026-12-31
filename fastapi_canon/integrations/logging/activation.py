from contextlib import AbstractContextManager
from dataclasses import dataclass

from fastapi_canon.integrations.base import LoggingIntegration
from fastapi_canon.logging.config import LoggingConfig
from fastapi_canon.service import Service


class AccessLog(LoggingIntegration):
    __slots__ = ()


@dataclass(frozen=True, slots=True, init=False)
class Logging(LoggingConfig, LoggingIntegration):
    def activate(self, service: str | Service) -> AbstractContextManager[None]:
        from fastapi_canon.logging.runtime import activated  # noqa: PLC0415 -- load logging parts only when used

        return activated(self, service)
