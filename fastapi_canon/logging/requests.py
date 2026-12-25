import logging
from time import perf_counter
from typing import NamedTuple
from uuid import uuid4

from fastapi import FastAPI
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .config import RequestLogging
from .context import log_context
from .tracing import trace_fields

logger = logging.getLogger("fastapi_canon.access")


def install_request_logging(
    app: FastAPI, options: RequestLogging | None = None
) -> None:
    build = app.build_middleware_stack

    def build_with_logging() -> ASGIApp:
        return _RequestLogging(build(), options)

    app.build_middleware_stack = build_with_logging  # type: ignore[method-assign]  # Install the per-app lazy stack wrapper.


class _RequestLogging:
    def __init__(self, app: ASGIApp, options: RequestLogging | None) -> None:
        self._app = app
        self._options = options

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket" and self._options is not None:
            from fastapi_canon.websockets.adapters import add_websocket_middleware  # noqa: PLC0415 -- load logging parts only when used

            from .websockets import WebSocketLogging  # noqa: PLC0415 -- load logging parts only when used

            add_websocket_middleware(scope, WebSocketLogging(self._options))
            with log_context():
                await self._app(scope, receive, send)
            return
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        if self._options is None:
            await self._observe(scope, receive, send, request_id=None)
            return
        request_id = uuid4().hex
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

        def record(event: str) -> None:
            duration_ms = (perf_counter() - started) * 1000
            route, operation = _route_fields(scope)
            level = logging.INFO
            if self._options is not None:
                threshold = self._options.slow_ms
                if status is not None and status >= 500:
                    level = logging.ERROR
                elif not completed or (
                    threshold is not None and duration_ms >= threshold
                ):
                    level = logging.WARNING
                elif (
                    status is not None
                    and 200 <= status < 300
                    and (path if route is None else route)
                    in self._options.exclude_success
                ):
                    return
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


class _RouteFields(NamedTuple):
    route: str | None
    operation: str | None


def _route_fields(scope: Scope) -> _RouteFields:
    route = scope.get("route")
    context = scope.get("fastapi", {}).get("effective_route_context")
    path = getattr(context, "path_format", None) or getattr(route, "path_format", None)
    operation = getattr(context, "unique_id", None) or getattr(route, "unique_id", None)
    return _RouteFields(
        path if isinstance(path, str) else None,
        operation if isinstance(operation, str) else None,
    )


def _outcome(status: int | None, *, completed: bool) -> str:
    if not completed:
        return "aborted"
    return "error" if status is not None and status >= 400 else "ok"
