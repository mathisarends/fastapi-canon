import logging
import sys
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from importlib.util import find_spec

import structlog
from structlog.stdlib import ProcessorFormatter
from structlog.typing import EventDict, Processor, WrappedLogger

from fastapi_canon.logging.config import Logging, Redaction
from fastapi_canon.logging.redaction import MaskSecrets
from fastapi_canon.logging.tracing import trace_fields
from fastapi_canon.service import Service

APPLICATION_LOGGER = "fastapi_canon.app"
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


def formatter_factory(
    config: Logging, service: Service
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


def _formatter(
    service: Service,
    *,
    stream: str,
    output: str,
    fields: Mapping[str, object],
    redaction: Redaction,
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
