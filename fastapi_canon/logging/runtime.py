from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from functools import partial
from importlib.util import find_spec
from threading import RLock
from typing import Protocol, TextIO

import structlog
from structlog.stdlib import ProcessorFormatter
from structlog.typing import EventDict, Processor, WrappedLogger

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.service import Service

from .context import log_context
from .jobs import activated_job_logging
from .redaction import MaskSecrets, RedactionSettings
from .tracing import trace_fields

type LogField = str | int | float | bool


class LoggingSettings(Protocol):
    @property
    def level(self) -> str:
        """Level of Canon and application loggers."""

    @property
    def format(self) -> str:
        """Output format of every record."""

    @property
    def stream(self) -> str:
        """Standard stream that receives the records."""

    @property
    def dependencies(self) -> str:
        """Level of third-party loggers."""

    @property
    def overrides(self) -> Mapping[str, str]:
        """Levels of individual loggers."""

    @property
    def redaction(self) -> RedactionSettings:
        """Secrets removed from every record."""

    @property
    def fields(self) -> Mapping[str, LogField]:
        """Static fields added to every record."""

    @property
    def include_extra(self) -> Sequence[str]:
        """Extra record attributes copied into the output."""

    @property
    def exclusive(self) -> bool:
        """Whether other handlers are detached while logging is active."""


_APP = "fastapi_canon.app"
_ACCESS_FIELDS = (
    "method",
    "route",
    "status",
    "duration_ms",
    "problem_code",
    "request_id",
    "trace_id",
    "span_id",
)
_lock = RLock()
_owners = 0
_active: tuple[LoggingSettings, Service] | None = None
_cleanup = ExitStack()


@contextmanager
def configured_logging(config: LoggingSettings, service: Service) -> Iterator[None]:
    global _active, _owners
    with _lock:
        if _active is None:
            with ExitStack() as stack:
                _install(config, service, stack)
                _cleanup.callback(stack.pop_all().close)
            _active = config, service
        elif _active != (config, service):
            raise FeatureConfigurationError(
                "Another application has different process-wide logging settings"
            )
        _owners += 1
    try:
        yield
    finally:
        with _lock:
            _owners -= 1
            if not _owners:
                _active = None
                _cleanup.close()


def formatter_factory(
    config: LoggingSettings, service: Service
) -> Callable[[], ProcessorFormatter]:
    return partial(
        _formatter,
        service,
        stream=config.stream,
        output=config.format,
        fields=dict(config.fields),
        redaction=config.redaction,
        extra=config.include_extra,
    )


def level_number(level: str) -> int:
    if level == "OFF":
        return logging.CRITICAL + 1
    return logging.getLevelNamesMapping()[level]


def _install(config: LoggingSettings, service: Service, stack: ExitStack) -> None:
    root = logging.getLogger()
    handler = OutputHandler(sys.stdout if config.stream == "stdout" else sys.stderr)
    stack.callback(handler.close)
    handler.setFormatter(formatter_factory(config, service)())
    levels = {
        "": config.dependencies,
        "fastapi_canon": config.level,
        _APP: config.level,
    }
    for name, level in config.overrides.items():
        levels[name] = level
        levels[f"{_APP}.{name}"] = level
    handler.addFilter(_OutputLevels(levels))
    if config.exclusive:
        _detach_handlers(stack)
    root.addHandler(handler)
    stack.callback(root.removeHandler, handler)
    for name, threshold in levels.items():
        target = logging.getLogger(name)
        stack.callback(target.setLevel, target.level)
        target.setLevel(level_number(threshold))

    access = logging.getLogger("uvicorn.access")
    access.addFilter(_server_access)
    stack.callback(access.removeFilter, _server_access)
    stack.enter_context(activated_job_logging(log_context))
    if structlog.is_configured():
        stack.callback(structlog.configure, **structlog.get_config())
    else:
        stack.callback(structlog.reset_defaults)
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.PositionalArgumentsFormatter(),
            ProcessorFormatter.wrap_for_formatter,
        ],
        context_class=dict,
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=_application_logger,
        cache_logger_on_first_use=False,
    )


class OutputHandler(logging.StreamHandler[TextIO]):
    def handleError(self, record: logging.LogRecord) -> None:
        if logging.raiseExceptions and sys.stderr is not None:
            sys.stderr.write("Canon could not emit a log record\n")


def _detach_handlers(stack: ExitStack) -> None:
    root = logging.getLogger()
    for target in (root, *root.manager.loggerDict.values()):
        if not isinstance(target, logging.Logger):
            continue
        foreign = [
            handler
            for handler in target.handlers
            if not isinstance(handler, (OutputHandler, logging.NullHandler))
        ]
        for handler in reversed(foreign):
            stack.callback(target.addHandler, handler)
            target.removeHandler(handler)
        if foreign and not any(
            isinstance(handler, OutputHandler) for handler in target.handlers
        ):
            stack.callback(setattr, target, "propagate", target.propagate)
            target.propagate = True


class _OutputLevels(logging.Filter):
    def __init__(self, levels: Mapping[str, str]) -> None:
        super().__init__()
        self._levels = {name: level_number(level) for name, level in levels.items()}

    def filter(self, record: logging.LogRecord) -> bool:
        name = record.name
        while name not in self._levels:
            name = name.rpartition(".")[0]
        return record.levelno >= self._levels[name]


def _server_access(record: logging.LogRecord) -> bool:
    return "request_id" not in structlog.contextvars.get_contextvars()


def _application_logger(name: str = "") -> logging.Logger:
    return logging.getLogger(f"{_APP}.{name}" if name else _APP)


def _formatter(
    service: Service,
    *,
    stream: str,
    output: str,
    fields: Mapping[str, LogField],
    redaction: RedactionSettings,
    extra: Sequence[str],
) -> ProcessorFormatter:
    access = structlog.stdlib.ExtraAdder(allow=_ACCESS_FIELDS)
    allowed = structlog.stdlib.ExtraAdder(allow=extra)

    def add_fields(logger: WrappedLogger, method: str, event: EventDict) -> EventDict:
        record: logging.LogRecord = event["_record"]
        if record.name == "fastapi_canon.access":
            return access(logger, method, event)
        if record.name == "uvicorn.error" and '"WebSocket %s"' in str(record.msg):
            event["event"] = "WebSocket handshake"
        return allowed(logger, method, event)

    def enrich(logger: WrappedLogger, method: str, event: EventDict) -> EventDict:
        record: logging.LogRecord = event["_record"]
        event.update(fields)
        event["logger"] = record.name.removeprefix(f"{_APP}.")
        event["service"] = service.name
        event["service_instance_id"] = service.instance_id
        for key, value in (
            ("environment", service.environment),
            ("service_version", service.version),
        ):
            if value is not None:
                event[key] = value
            else:
                event.pop(key, None)
        if record.name != "fastapi_canon.access" or "connection_id" in event:
            event.update(trace_fields())
        return event

    processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        enrich,
        ProcessorFormatter.remove_processors_meta,
        structlog.processors.format_exc_info,
    ]
    mask = MaskSecrets(redaction)
    if output == "json":
        processors.extend(
            [
                structlog.processors.TimeStamper(fmt="iso", utc=True),
                mask,
                structlog.processors.JSONRenderer(separators=(",", ":")),
            ]
        )
    else:
        processors.extend(
            [
                structlog.processors.TimeStamper(fmt="%H:%M:%S", utc=False),
                _compact,
                mask,
                structlog.dev.ConsoleRenderer(
                    colors=(sys.stdout if stream == "stdout" else sys.stderr).isatty()
                    and (sys.platform != "win32" or find_spec("colorama") is not None),
                    pad_event_to=0,
                    exception_formatter=structlog.dev.plain_traceback,
                ),
            ]
        )
    return ProcessorFormatter(
        foreign_pre_chain=[add_fields],
        processors=processors,
    )


def _compact(logger: WrappedLogger, method: str, event: EventDict) -> EventDict:
    event.pop("service_instance_id")
    event.pop("service")
    if event.pop("logger") == "fastapi_canon.access":
        route = event.pop("route") or "<unmatched>"
        status = event.pop("status")
        result = "aborted" if event["event"] == "http.request.aborted" else status
        event["event"] = (
            f"{event.pop('method')} {route}  {result}  {event.pop('duration_ms'):g}ms"
        )
    if "request_id" in event:
        event["rid"] = str(event.pop("request_id"))[:8]
    return event
