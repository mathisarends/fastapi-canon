import os
from dataclasses import dataclass
from uuid import uuid4

from fastapi_canon.errors import FeatureConfigurationError

_instances: dict[int, str] = {}


@dataclass(frozen=True, slots=True, kw_only=True)
class Service:
    name: str
    version: str | None = None
    environment: str | None = None

    def __post_init__(self) -> None:
        for field in ("name", "version", "environment"):
            value = getattr(self, field)
            if field != "name" and value is None:
                continue
            if not isinstance(value, str) or not value.strip():
                raise FeatureConfigurationError(
                    f"service.{field} must be a non-empty string"
                )

    @property
    def instance_id(self) -> str:
        pid = os.getpid()
        if pid not in _instances:
            _instances.setdefault(pid, str(uuid4()))
        return _instances[pid]


def as_service(service: str | Service) -> Service:
    return service if isinstance(service, Service) else Service(name=service)
