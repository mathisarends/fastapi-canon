from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from math import isfinite
from types import MappingProxyType
from typing import Literal, get_args

from fastapi_canon.errors import FeatureConfigurationError

type _Level = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


@dataclass(frozen=True, slots=True, kw_only=True)
class RequestLogging:
    exclude_success: Sequence[str] = ()
    slow_ms: float | None = None

    def __post_init__(self) -> None:
        routes = self.exclude_success
        if not isinstance(routes, (tuple, list)) or any(
            not isinstance(route, str) or not route.startswith("/") for route in routes
        ):
            raise FeatureConfigurationError("exclude_success expects route templates")
        object.__setattr__(self, "exclude_success", tuple(routes))
        if self.slow_ms is not None and (
            isinstance(self.slow_ms, bool)
            or not isinstance(self.slow_ms, (int, float))
            or not isfinite(self.slow_ms)
            or self.slow_ms <= 0
        ):
            raise FeatureConfigurationError("slow_ms must be finite and positive")


@dataclass(frozen=True, slots=True, kw_only=True)
class Logging:
    service: str
    level: _Level = "INFO"
    format: Literal["json", "console"] = "json"
    dependencies: _Level = "WARNING"
    overrides: Mapping[str, _Level] = field(default_factory=dict)
    requests: RequestLogging = field(default_factory=RequestLogging)

    def __post_init__(self) -> None:
        if not isinstance(self.service, str) or not self.service.strip():
            raise FeatureConfigurationError("logging.service must be a non-empty name")
        if self.format not in ("json", "console"):
            raise FeatureConfigurationError("logging.format must be json or console")
        if not isinstance(self.requests, RequestLogging):
            raise FeatureConfigurationError("logging.requests must be RequestLogging")
        if not isinstance(self.overrides, Mapping) or any(
            not isinstance(name, str) or not name.strip() for name in self.overrides
        ):
            raise FeatureConfigurationError("logging.overrides expects logger names")
        for level in (self.level, self.dependencies, *self.overrides.values()):
            if level not in get_args(_Level.__value__):
                raise FeatureConfigurationError(f"Invalid logging level: {level!r}")
        object.__setattr__(self, "overrides", MappingProxyType(dict(self.overrides)))
