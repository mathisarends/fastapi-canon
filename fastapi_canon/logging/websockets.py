import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import uuid4

from structlog.contextvars import bound_contextvars

from fastapi_canon.logging.config import RequestLogging
from fastapi_canon.websockets import (
    Middleware,
    RpcConnectionOutcome,
    RpcConnectionScope,
    RpcRequestOutcome,
    RpcRequestScope,
)

logger = logging.getLogger("fastapi_canon.access")


class WebSocketLogging(Middleware):
    def __init__(self, options: RequestLogging) -> None:
        self._options = options

    @asynccontextmanager
    async def connection(self, scope: RpcConnectionScope) -> AsyncGenerator[None]:
        with bound_contextvars(connection_id=uuid4().hex):
            try:
                yield
            finally:
                if scope.outcome is not None:
                    self._record(scope.endpoint.path, "WS", scope.outcome)

    @asynccontextmanager
    async def request(self, scope: RpcRequestScope) -> AsyncGenerator[None]:
        with bound_contextvars(request_id=uuid4().hex):
            try:
                yield
            finally:
                if scope.outcome is not None and scope.endpoint is not None:
                    method = scope.method.name if scope.method else "RPC"
                    self._record(scope.endpoint.path, method, scope.outcome)

    def _record(
        self,
        route: str,
        method: str,
        outcome: RpcRequestOutcome | RpcConnectionOutcome,
    ) -> None:
        event = (
            "websocket.connection"
            if isinstance(outcome, RpcConnectionOutcome)
            else "rpc.request"
        )
        duration = outcome.duration_seconds * 1000
        status = _status(outcome)
        threshold = self._options.slow_ms
        slow = (
            isinstance(outcome, RpcRequestOutcome)
            and threshold is not None
            and duration >= threshold
        )
        if status == "ok" and not slow and route in self._options.exclude_success:
            return
        logger.log(
            logging.WARNING if slow or status == "error" else logging.INFO,
            event,
            extra={
                "method": method,
                "route": route,
                "status": status,
                "duration_ms": round(duration, 2),
            },
        )


def _status(outcome: RpcRequestOutcome | RpcConnectionOutcome) -> str:
    if isinstance(outcome, RpcConnectionOutcome) and outcome.rejection is not None:
        return "rejected"
    if outcome.cancelled:
        return "cancelled"
    if outcome.error is not None or (
        isinstance(outcome, RpcRequestOutcome) and outcome.error_code is not None
    ):
        return "error"
    return "ok"
