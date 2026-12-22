import logging
import sys
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from threading import RLock
from typing import TextIO

import structlog
from structlog.stdlib import ProcessorFormatter

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.logging.config import Logging
from fastapi_canon.logging.context import log_context
from fastapi_canon.logging.formatting import APPLICATION_LOGGER, formatter_factory
from fastapi_canon.logging.jobs import correlated_jobs
from fastapi_canon.service import Service, as_service

_lock = RLock()
_owners = 0
_active: tuple[Logging, Service] | None = None
_cleanup = ExitStack()


@contextmanager
def activate_logging(config: Logging, *, service: str | Service) -> Iterator[None]:
    global _active, _owners
    service = as_service(service)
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


def level_number(level: str) -> int:
    if level == "OFF":
        return logging.CRITICAL + 1
    return logging.getLevelNamesMapping()[level]


def _install(config: Logging, service: Service, stack: ExitStack) -> None:
    root = logging.getLogger()
    handler = OutputHandler(sys.stdout if config.stream == "stdout" else sys.stderr)
    stack.callback(handler.close)
    handler.setFormatter(formatter_factory(config, service)())
    levels: dict[str, str] = {
        "": config.dependencies,
        "fastapi_canon": config.level,
        APPLICATION_LOGGER: config.level,
    }
    for name, level in config.overrides.items():
        levels[name] = level
        levels[f"{APPLICATION_LOGGER}.{name}"] = level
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
    stack.enter_context(correlated_jobs(log_context))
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
    return logging.getLogger(
        f"{APPLICATION_LOGGER}.{name}" if name else APPLICATION_LOGGER
    )
