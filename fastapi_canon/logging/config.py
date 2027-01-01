from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from math import isfinite
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, Self, get_args

from pydantic import SecretBytes, SecretStr

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.references import FieldRef, ReadSetting, field_references
from fastapi_canon.validation import is_positive_number

from .exclusions import Handler, Reference, job_handlers, references
from .literals import SecretSource, checked_secrets
from .names import SecretNames

if TYPE_CHECKING:
    from .redaction import MaskSecrets

type _Level = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
type _LoggerLevel = _Level | Literal["OFF"]
type _Field = str | int | float | bool

_LEVELS = get_args(_Level.__value__)
_REFERABLE = ("level", "dependencies", "format", "stream")
_LEVEL_NUMBERS = logging.getLevelNamesMapping()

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
        "job_name",
        "job_id",
        "operation",
        "outcome",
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
    secrets: Sequence[SecretStr | SecretBytes | None] = ()
    secret_source: SecretSource | None = field(default=None, repr=False)
    keys: Sequence[str] = ()
    query_params: Sequence[str] = ()
    patterns: Sequence[re.Pattern[str]] = ()

    def __post_init__(self) -> None:
        if self.secret_source is not None and not callable(self.secret_source):
            raise FeatureConfigurationError("redaction.secret_source must be callable")
        object.__setattr__(self, "secrets", checked_secrets(self.secrets))
        object.__setattr__(self, "keys", _names(self.keys, "redaction.keys"))
        object.__setattr__(
            self, "query_params", _names(self.query_params, "redaction.query_params")
        )
        object.__setattr__(self, "patterns", _patterns(self.patterns))

    def processor(self) -> MaskSecrets:
        from .redaction import MaskSecrets  # noqa: PLC0415 -- load logging parts only when used

        return MaskSecrets(
            SecretNames(self.keys, self.query_params),
            self.patterns,
            self.secrets,
            source=self.secret_source,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class JobLogging:
    exclude_success: Sequence[Handler] = ()
    slow_ms: float | None = None
    completed: _Level = "INFO"
    failed: _Level = "ERROR"
    cancelled: _Level = "INFO"
    slow: _Level = "WARNING"

    def __post_init__(self) -> None:
        object.__setattr__(self, "exclude_success", job_handlers(self.exclude_success))
        _validate_slow_ms(self.slow_ms)
        _validate_levels(
            completed=self.completed,
            failed=self.failed,
            cancelled=self.cancelled,
            slow=self.slow,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class RequestLogging:
    enabled: bool = True
    exclude_success: Sequence[Reference] = ()
    slow_ms: float | None = None
    completed: _Level = "INFO"
    client_error: _Level = "INFO"
    server_error: _Level = "ERROR"
    slow: _Level = "WARNING"
    aborted: _Level = "WARNING"

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise FeatureConfigurationError("requests.enabled must be a bool")
        object.__setattr__(self, "exclude_success", references(self.exclude_success))
        _validate_slow_ms(self.slow_ms)
        _validate_levels(
            completed=self.completed,
            client_error=self.client_error,
            server_error=self.server_error,
            slow=self.slow,
            aborted=self.aborted,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class LoggingConfig:
    level: _Level = "INFO"
    format: Literal["json", "console"] = "json"
    stream: Literal["stdout", "stderr"] = "stderr"
    dependencies: _Level = "WARNING"
    overrides: Mapping[str, _LoggerLevel] = field(default_factory=dict)
    requests: RequestLogging = field(default_factory=RequestLogging)
    jobs: JobLogging = field(default_factory=JobLogging)
    redaction: Redaction = field(default_factory=Redaction)
    fields: Mapping[str, _Field] = field(default_factory=dict)
    include_extra: Sequence[str] = ()
    exclusive: bool = False

    def __post_init__(self) -> None:
        _validate_output(self.format, self.stream, exclusive=self.exclusive)
        _validate_sections(self.redaction, self.requests, self.jobs)
        object.__setattr__(self, "overrides", _levels(self))
        object.__setattr__(
            self,
            "include_extra",
            _field_names(self.include_extra, "logging.include_extra"),
        )
        object.__setattr__(self, "fields", _static_fields(self.fields))

    @property
    def referenced_settings(self) -> tuple[FieldRef, ...]:
        return field_references(getattr(self, name) for name in _REFERABLE)

    def with_settings(self, read: ReadSetting) -> Self:
        config = self
        for name in _REFERABLE:
            option: object = getattr(self, name)
            if not isinstance(option, FieldRef):
                continue
            value: Any = read(option)
            try:
                config = replace(config, **{name: value})
            except FeatureConfigurationError:
                raise FeatureConfigurationError(
                    f"logging.{name} from {option.label} has an invalid value"
                ) from None
        return config


def require_settings(config: LoggingConfig) -> None:
    for name in _REFERABLE:
        option: object = getattr(config, name)
        if isinstance(option, FieldRef):
            raise FeatureConfigurationError(
                f"logging.{name} reads {option.label}. Pass this Logging to an "
                "Application or Worker, which loads the settings first."
            )


def level_number(level: str) -> int:
    if level == "OFF":
        return logging.CRITICAL + 1
    return _LEVEL_NUMBERS[level]


def _patterns(patterns: Sequence[re.Pattern[str]]) -> tuple[re.Pattern[str], ...]:
    if not isinstance(patterns, (list, tuple)) or any(
        not isinstance(pattern, re.Pattern) or not isinstance(pattern.pattern, str)
        for pattern in patterns
    ):
        raise FeatureConfigurationError(
            "redaction.patterns expects compiled text patterns"
        )
    return tuple(patterns)


def _validate_slow_ms(slow_ms: float | None) -> None:
    if slow_ms is not None and not is_positive_number(slow_ms):
        raise FeatureConfigurationError("slow_ms must be finite and positive")


def _validate_sections(redaction: object, requests: object, jobs: object) -> None:
    if not isinstance(jobs, JobLogging):
        raise FeatureConfigurationError("logging.jobs must be JobLogging")
    if not isinstance(redaction, Redaction):
        raise FeatureConfigurationError("logging.redaction must be Redaction")
    if not isinstance(requests, RequestLogging):
        raise FeatureConfigurationError("logging.requests must be RequestLogging")


def _validate_output(output: object, stream: object, *, exclusive: object) -> None:
    if not isinstance(stream, FieldRef) and stream not in ("stdout", "stderr"):
        raise FeatureConfigurationError("logging.stream must be stdout or stderr")
    if not isinstance(output, FieldRef) and output not in ("json", "console"):
        raise FeatureConfigurationError("logging.format must be json or console")
    if not isinstance(exclusive, bool):
        raise FeatureConfigurationError("logging.exclusive must be a bool")


def _levels(config: LoggingConfig) -> Mapping[str, _LoggerLevel]:
    if not isinstance(config.overrides, Mapping):
        raise FeatureConfigurationError("logging.overrides expects logger names")
    _names(tuple(config.overrides), "logging.overrides")
    _validate_levels(
        **{
            name: level
            for name in ("level", "dependencies")
            if not isinstance(level := getattr(config, name), FieldRef)
        }
    )
    for override in config.overrides.values():
        if override not in (*_LEVELS, "OFF"):
            raise FeatureConfigurationError(f"Invalid logging level: {override!r}")
    return MappingProxyType(dict(config.overrides))


def _validate_levels(**levels: str) -> None:
    for name, level in levels.items():
        if level not in _LEVELS:
            raise FeatureConfigurationError(
                f"Invalid logging level for {name}: {level!r}"
            )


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
