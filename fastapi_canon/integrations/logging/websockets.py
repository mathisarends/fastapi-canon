import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import uuid4

from structlog.contextvars import bound_contextvars

from fastapi_canon.logging.config import RequestLogging
from fastapi_canon.websockets import (
    ConnectionOutcome,
    ConnectionScope,
    Middleware,
    RequestOutcome,
    RequestScope,
)
from fastapi_canon.websockets.endpoints import (
    MethodEndpoint,
    SocketEndpoint,
    StreamEndpoint,
    route_name,
)

logger = logging.getLogger("fastapi_canon.access")


class WebSocketLogging(Middleware):
    def __init__(self, options: RequestLogging) -> None:
        self._options = options

    @asynccontextmanager
    async def connection(self, scope: ConnectionScope) -> AsyncGenerator[None]:
        try:
            yield
        finally:
            if scope.outcome is not None:
                endpoint = scope.endpoint
                operation = (
                    route_name(endpoint)
                    if isinstance(endpoint, (StreamEndpoint, SocketEndpoint))
                    else None
                )
                reference = (
                    endpoint.declaration
                    if isinstance(endpoint, MethodEndpoint)
                    else None
                )
                self._record(
                    endpoint.path, operation, scope.outcome, reference=reference
                )

    @asynccontextmanager
    async def request(self, scope: RequestScope) -> AsyncGenerator[None]:
        with bound_contextvars(request_id=uuid4().hex):
            try:
                yield
            finally:
                if scope.outcome is not None and scope.endpoint is not None:
                    operation = scope.method.name if scope.method else None
                    self._record(scope.endpoint.path, operation, scope.outcome)

    def _record(
        self,
        route: str,
        operation: str | None,
        outcome: RequestOutcome | ConnectionOutcome,
        *,
        reference: object | None = None,
    ) -> None:
        if not self._options.enabled:
            return
        event = (
            "websocket.connection"
            if isinstance(outcome, ConnectionOutcome)
            else "websocket.request"
        )
        duration = outcome.duration_seconds * 1000
        result = _outcome(outcome)
        threshold = self._options.slow_ms
        slow = (
            isinstance(outcome, RequestOutcome)
            and threshold is not None
            and duration >= threshold
        )
        excluded = self._options.exclude_success
        if (
            result == "ok"
            and not slow
            and (route in excluded or any(item is reference for item in excluded))
        ):
            return
        logger.log(
            logging.WARNING if slow or result == "error" else logging.INFO,
            event,
            extra={
                "method": "WEBSOCKET",
                "operation": operation,
                "route": route,
                "outcome": result,
                "duration_ms": round(duration, 2),
            },
        )


def _outcome(outcome: RequestOutcome | ConnectionOutcome) -> str:
    if isinstance(outcome, ConnectionOutcome) and outcome.status is not None:
        return "rejected"
    if outcome.cancelled:
        return "cancelled"
    if outcome.error is not None or (
        isinstance(outcome, RequestOutcome) and outcome.code is not None
    ):
        return "error"
    return "ok"
