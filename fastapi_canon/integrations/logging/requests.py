import logging
from time import perf_counter
from typing import NamedTuple
from uuid import uuid4

from fastapi import FastAPI
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from fastapi_canon.logging.config import RequestLogging, level_number
from fastapi_canon.logging.context import log_context
from fastapi_canon.logging.tracing import trace_fields
from fastapi_canon.routing import route_provenance
from fastapi_canon.traversal import matched_route

logger = logging.getLogger("fastapi_canon.access")
_DEFAULT_REQUESTS = RequestLogging()


def install_request_logging(
    app: FastAPI, options: RequestLogging | None = None
) -> None:
    if options is None or options.enabled:
        app.add_middleware(_MarkUnhandledErrors)
    build = app.build_middleware_stack

    def build_with_logging() -> ASGIApp:
        return _RequestLogging(build(), options)

    app.build_middleware_stack = build_with_logging  # type: ignore[method-assign]  # Install the per-app lazy stack wrapper.


class _MarkUnhandledErrors:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await self.app(scope, receive, send)
        except Exception:
            if scope["type"] == "http":
                scope["_canon_failure_reported"] = True
            raise


class _RequestLogging:
    def __init__(self, app: ASGIApp, options: RequestLogging | None) -> None:
        self._app = app
        self._options = options

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket" and self._options is not None:
            from fastapi_canon.websockets.adapters import add_websocket_middleware  # noqa: PLC0415 -- load logging parts only when used

            from .websockets import WebSocketLogging  # noqa: PLC0415 -- load logging parts only when used

            add_websocket_middleware(scope, WebSocketLogging(self._options))
            with log_context(connection_id=uuid4().hex):
                await self._app(scope, receive, send)
            return
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        if self._options is None:
            await self._observe(scope, receive, send, request_id=None)
            return
        request_id = uuid4().hex
        if self._options.enabled:
            scope["_canon_request_id"] = request_id
        with log_context(request_id=request_id):
            await self._observe(scope, receive, send, request_id=request_id)

    async def _observe(  # noqa: C901 -- follows one request from start to end
        self, scope: Scope, receive: Receive, send: Send, *, request_id: str | None
    ) -> None:
        started = perf_counter()
        correlation = trace_fields()
        path = scope["path"].removeprefix(scope.get("root_path", ""))
        if request_id is not None:
            correlation["request_id"] = request_id
        status: int | None = None
        completed = False
        options = self._options or _DEFAULT_REQUESTS
        threshold = options.slow_ms

        def record(event: str) -> None:
            if not options.enabled:
                return
            duration_ms = (perf_counter() - started) * 1000
            route, operation = _route_fields(scope)
            stream = scope.get("_canon_stream_outcome")
            slow = threshold is not None and duration_ms >= threshold
            fast_success = (
                completed and not slow and status is not None and 200 <= status < 300
            )
            if (
                fast_success
                and options.exclude_success
                and stream in {None, "ok"}
                and _excluded(options, scope, path if route is None else route)
            ):
                return
            level = _access_level(
                options,
                status,
                completed=completed,
                slow=slow,
                reported="_canon_failure_reported" in scope,
            )
            if self._options is not None:
                duration_ms = round(duration_ms, 2)
            fields: dict[str, object] = {
                "event": event,
                "method": scope["method"],
                "route": route,
                "status": status,
                "operation": operation,
                "outcome": _outcome(status, completed=completed),
                "duration_ms": duration_ms,
                **correlation,
            }
            problem = scope.get("_canon_problem_code")
            if problem is not None and status == scope.get("_canon_problem_status"):
                fields["problem_code"] = problem
            if stream is not None and self._options is not None:
                _record_stream(scope, fields, stream if completed else "aborted")
            logger.log(level, event, extra=fields)

        async def observe_send(message: Message) -> None:
            nonlocal status, completed
            if request_id is not None and message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)
            if message["type"] == "http.response.start":
                status = message["status"]
            elif completed:
                return
            elif (
                message["type"] == "http.response.body"
                and not message.get("more_body", False)
            ) or message["type"] == "http.response.pathsend":
                completed = True
                record("http.request.completed")

        try:
            await self._app(scope, receive, observe_send)
        finally:
            if not completed:
                record("http.request.aborted")


def _access_level(
    options: RequestLogging,
    status: int | None,
    *,
    completed: bool,
    slow: bool,
    reported: bool,
) -> int:
    if not completed:
        return level_number(options.aborted)
    if status is None or status < 400:
        return level_number(options.slow if slow else options.completed)
    level = level_number(
        options.server_error if status >= 500 else options.client_error
    )
    if slow:
        level = max(level, level_number(options.slow))
    return min(level, logging.WARNING) if status >= 500 and reported else level


def _excluded(options: RequestLogging, scope: Scope, path: str) -> bool:
    if path in options.exclude_success:
        return True
    route = scope.get("route")
    provenance = route_provenance(getattr(route, "openapi_extra", None))
    endpoint = provenance.endpoint if provenance else getattr(route, "endpoint", None)
    return any(item is endpoint for item in options.exclude_success)


def _record_stream(scope: Scope, fields: dict[str, object], outcome: str) -> None:
    event = "sse.stream.aborted" if outcome == "aborted" else "sse.stream.completed"
    stream = {**fields, "event": event, "outcome": outcome}
    if outcome == "error":
        stream["problem_code"] = scope["_canon_stream_code"]
    logging.getLogger("fastapi_canon.operations").log(
        logging.INFO if outcome == "ok" else logging.WARNING, event, extra=stream
    )


class _RouteFields(NamedTuple):
    route: str | None
    operation: str | None


def _route_fields(scope: Scope) -> _RouteFields:
    route = matched_route(scope)
    path = getattr(route, "path_format", None)
    operation = getattr(route, "unique_id", None) or None
    return _RouteFields(
        path if isinstance(path, str) else None,
        operation if isinstance(operation, str) else None,
    )


def _outcome(status: int | None, *, completed: bool) -> str:
    if not completed:
        return "aborted"
    return "error" if status is not None and status >= 400 else "ok"
