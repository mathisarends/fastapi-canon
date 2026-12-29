import logging
import sys
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from importlib.util import find_spec

import structlog
from structlog.stdlib import ProcessorFormatter
from structlog.typing import EventDict, Processor, WrappedLogger

from fastapi_canon.service import Service

from .config import LoggingConfig, Redaction
from .jobs import JOB_LOGGER
from .tracing import trace_fields

APPLICATION_LOGGER = "fastapi_canon.app"
_UVICORN_EVENTS = {
    "Application startup complete.": "service.started",
    "Application shutdown complete.": "service.stopped",
    "Application startup failed. Exiting.": "service.startup_failed",
    "Application shutdown failed. Exiting.": "service.shutdown_failed",
}
_ACCESS_FIELDS = (
    "method",
    "operation",
    "outcome",
    "route",
    "status",
    "duration_ms",
    "problem_code",
    "request_id",
    "trace_id",
    "span_id",
)


def formatter_factory(
    config: LoggingConfig, service: Service
) -> Callable[[], ProcessorFormatter]:
    return partial(
        _formatter,
        service,
        stream=config.stream,
        output=config.format,
        fields={"schema_version": 1, **config.fields},
        redaction=config.redaction,
        extra=config.include_extra,
    )


def _server_event(record: logging.LogRecord, message: str) -> str:
    if record.name == "uvicorn.error":
        if '"WebSocket %s"' in str(record.msg):
            return "WebSocket handshake"
        return _UVICORN_EVENTS.get(message, message)
    if record.name == "fastapi_canon.cli.worker":
        return str(getattr(record, "event", message))
    return message


def _formatter(
    service: Service,
    *,
    stream: str,
    output: str,
    fields: Mapping[str, object],
    redaction: Redaction,
    extra: Sequence[str],
) -> ProcessorFormatter:
    access = structlog.stdlib.ExtraAdder(allow=(*_ACCESS_FIELDS, *extra))
    allowed = structlog.stdlib.ExtraAdder(allow=extra)

    def add_fields(logger: WrappedLogger, method: str, event: EventDict) -> EventDict:
        record: logging.LogRecord = event["_record"]
        if record.name in {
            "fastapi_canon.access",
            "fastapi_canon.operations",
            JOB_LOGGER,
        }:
            return access(logger, method, event)
        event["event"] = _server_event(record, event["event"])
        return allowed(logger, method, event)

    def enrich(_logger: WrappedLogger, _method: str, event: EventDict) -> EventDict:
        record: logging.LogRecord = event["_record"]
        event.update(fields)
        event["logger"] = record.name.removeprefix(f"{APPLICATION_LOGGER}.")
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
    mask = redaction.processor()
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


def _compact(_logger: WrappedLogger, _method: str, event: EventDict) -> EventDict:
    event.pop("schema_version")
    event.pop("service_instance_id")
    event.pop("service")
    if event.pop("logger") == "fastapi_canon.access":
        route = event.pop("route") or "<unmatched>"
        status = event.pop("status", None)
        outcome = event.pop("outcome")
        result = outcome if status is None or outcome == "aborted" else status
        event["event"] = (
            f"{event.pop('method')} {route}  {result}  {event.pop('duration_ms'):g}ms"
        )
    elif isinstance(event.get("event"), str):
        event["event"] = event["event"].rstrip("\r\n")
    if "request_id" in event:
        event["rid"] = str(event.pop("request_id"))[:8]
    return event
