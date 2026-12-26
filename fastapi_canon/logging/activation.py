from contextlib import AbstractContextManager
from dataclasses import dataclass

from fastapi_canon.service import Service

from .config import LoggingConfig


@dataclass(frozen=True, slots=True, init=False)
class Logging(LoggingConfig):
    def activate(self, service: str | Service) -> AbstractContextManager[None]:
        from .runtime import activated  # noqa: PLC0415 -- load logging parts only when used

        return activated(self, service)
