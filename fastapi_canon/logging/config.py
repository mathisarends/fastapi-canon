from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from math import isfinite
from types import MappingProxyType
from typing import Literal, get_args

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.service import Service, as_service

type _Level = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
type _LoggerLevel = _Level | Literal["OFF"]
type _Field = str | int | float | bool

_RESERVED = frozenset(
    {
        "event",
        "logger",
        "level",
        "timestamp",
        "service",
        "service_version",
        "environment",
        "service_instance_id",
        "trace_id",
        "span_id",
        "request_id",
        "connection_id",
        "method",
        "route",
        "status",
        "duration_ms",
        "problem_code",
        "exception",
        "exc_info",
        "exc_text",
        "stack",
        "stack_info",
        "positional_args",
        "msg",
        "args",
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class Redaction:
    keys: Sequence[str] = ()
    query_params: Sequence[str] = ()
    patterns: Sequence[re.Pattern[str]] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "keys", _names(self.keys, "redaction.keys"))
        object.__setattr__(
            self, "query_params", _names(self.query_params, "redaction.query_params")
        )
        object.__setattr__(self, "patterns", _patterns(self.patterns))


@dataclass(frozen=True, slots=True, kw_only=True)
class RequestLogging:
    exclude_success: Sequence[str] = ()
    slow_ms: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "exclude_success", _route_templates(self.exclude_success)
        )
        _validate_slow_ms(self.slow_ms)


@dataclass(frozen=True, slots=True, kw_only=True)
class Logging:
    level: _Level = "INFO"
    format: Literal["json", "console"] = "json"
    stream: Literal["stdout", "stderr"] = "stdout"
    dependencies: _Level = "WARNING"
    overrides: Mapping[str, _LoggerLevel] = field(default_factory=dict)
    requests: RequestLogging = field(default_factory=RequestLogging)
    redaction: Redaction = field(default_factory=Redaction)
    fields: Mapping[str, _Field] = field(default_factory=dict)
    include_extra: Sequence[str] = ()
    exclusive: bool = False

    def __post_init__(self) -> None:
        _validate_output(self.format, self.stream, exclusive=self.exclusive)
        _validate_sections(self.redaction, self.requests)
        object.__setattr__(self, "overrides", _levels(self))
        object.__setattr__(
            self,
            "include_extra",
            _field_names(self.include_extra, "logging.include_extra"),
        )
        object.__setattr__(self, "fields", _static_fields(self.fields))

    def activate(self, *, service: str | Service) -> AbstractContextManager[None]:
        from .runtime import configured_logging

        return configured_logging(self, as_service(service))

    def uvicorn_config(self, *, service: str | Service) -> UvicornConfig:
        return UvicornConfig(self, as_service(service))


class UvicornConfig(dict[str, object]):
    def __init__(self, config: Logging, service: Service) -> None:
        from .runtime import (
            OutputHandler,
            formatter_factory,
            level_number,
        )

        level = config.overrides.get("uvicorn", config.level)
        super().__init__(
            version=1,
            disable_existing_loggers=False,
            formatters={"canon": {"()": formatter_factory(config, service)}},
            handlers={
                "canon": {
                    "()": OutputHandler,
                    "formatter": "canon",
                    "stream": f"ext://sys.{config.stream}",
                },
            },
            loggers={
                "uvicorn": {
                    "handlers": ["canon"],
                    "level": level_number(level),
                    "propagate": False,
                },
                "uvicorn.error": {
                    "level": level_number(config.overrides.get("uvicorn.error", level)),
                    "propagate": True,
                },
                "uvicorn.access": {"handlers": [], "propagate": False},
            },
        )


def _patterns(patterns: Sequence[re.Pattern[str]]) -> tuple[re.Pattern[str], ...]:
    if not isinstance(patterns, (list, tuple)) or any(
        not isinstance(pattern, re.Pattern) or not isinstance(pattern.pattern, str)
        for pattern in patterns
    ):
        raise FeatureConfigurationError(
            "redaction.patterns expects compiled text patterns"
        )
    return tuple(patterns)


def _route_templates(routes: Sequence[str]) -> tuple[str, ...]:
    if not isinstance(routes, (tuple, list)) or any(
        not isinstance(route, str) or not route.startswith("/") for route in routes
    ):
        raise FeatureConfigurationError("exclude_success expects route templates")
    return tuple(routes)


def _validate_slow_ms(slow_ms: float | None) -> None:
    if slow_ms is not None and (
        isinstance(slow_ms, bool)
        or not isinstance(slow_ms, (int, float))
        or not isfinite(slow_ms)
        or slow_ms <= 0
    ):
        raise FeatureConfigurationError("slow_ms must be finite and positive")


def _validate_sections(redaction: object, requests: object) -> None:
    if not isinstance(redaction, Redaction):
        raise FeatureConfigurationError("logging.redaction must be Redaction")
    if not isinstance(requests, RequestLogging):
        raise FeatureConfigurationError("logging.requests must be RequestLogging")


def _validate_output(output: str, stream: str, *, exclusive: object) -> None:
    if stream not in ("stdout", "stderr"):
        raise FeatureConfigurationError("logging.stream must be stdout or stderr")
    if output not in ("json", "console"):
        raise FeatureConfigurationError("logging.format must be json or console")
    if not isinstance(exclusive, bool):
        raise FeatureConfigurationError("logging.exclusive must be a bool")


def _levels(config: Logging) -> Mapping[str, _LoggerLevel]:
    if not isinstance(config.overrides, Mapping):
        raise FeatureConfigurationError("logging.overrides expects logger names")
    _names(tuple(config.overrides), "logging.overrides")
    levels = get_args(_Level.__value__)
    for level in (config.level, config.dependencies):
        if level not in levels:
            raise FeatureConfigurationError(f"Invalid logging level: {level!r}")
    for override in config.overrides.values():
        if override not in (*levels, "OFF"):
            raise FeatureConfigurationError(f"Invalid logging level: {override!r}")
    return MappingProxyType(dict(config.overrides))


def _static_fields(fields: Mapping[str, _Field]) -> Mapping[str, _Field]:
    if not isinstance(fields, Mapping) or any(
        not isinstance(value, (str, int, float))
        or (isinstance(value, float) and not isfinite(value))
        for value in fields.values()
    ):
        raise FeatureConfigurationError("logging.fields expects scalar values")
    _field_names(tuple(fields), "logging.fields")
    return MappingProxyType(dict(fields))


def _field_names(values: Sequence[str], option: str) -> tuple[str, ...]:
    names = _names(values, option)
    for name in names:
        if name in _RESERVED or name.startswith("_"):
            raise FeatureConfigurationError(f"Reserved logging field: {name}")
    return names


def _names(values: Sequence[str], option: str) -> tuple[str, ...]:
    if not isinstance(values, (list, tuple)) or any(
        not isinstance(value, str) or not value.strip() for value in values
    ):
        raise FeatureConfigurationError(f"{option} expects a sequence of names")
    return tuple(values)
