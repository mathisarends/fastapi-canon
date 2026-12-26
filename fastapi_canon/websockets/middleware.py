from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol, Self

from .activity import NotifyActivity, activity_for
from .connection import (
    Connection,
    ConnectionClose,
    Disconnect,
    Handshake,
    WebSocketConnection,
)
from .constants import LOGGER_NAME
from .envelopes import RequestId
from .protocol import (
    MethodDefinition,
    StreamDefinition,
)

logger: logging.Logger = logging.getLogger(LOGGER_NAME)


class EndpointInfo(Protocol):
    @property
    def name(self) -> str:
        """Endpoint name."""

    @property
    def path(self) -> str:
        """WebSocket path the endpoint serves."""


class StreamEndpointInfo(EndpointInfo, Protocol):
    @property
    def stream(self) -> StreamDefinition:
        """Definition of the binary stream this endpoint serves."""


class ServedEndpoint(EndpointInfo, Protocol):
    @property
    def middleware(self) -> tuple[Middleware, ...]:
        """Middleware declared for this endpoint."""


@dataclass(frozen=True, slots=True)
class RequestContext:
    raw_request: object
    method: str | None
    request_id: RequestId
    notification: bool
    connection: Connection | None = None
    metadata: Mapping[str, str] | None = None


@dataclass(frozen=True, slots=True)
class ConnectionOutcome:
    accepted: bool
    close_code: ConnectionClose | None
    raw_close_code: int | None
    duration_seconds: float
    status: int | None = None
    code: str | None = None
    error: BaseException | None = None
    cancelled: bool = False
    accepted_duration_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class RequestOutcome:
    response: object | None
    duration_seconds: float
    error: BaseException | None = None
    cancelled: bool = False
    code: str | None = None


@dataclass(frozen=True, slots=True)
class StreamOutcome:
    close_code: ConnectionClose | None
    raw_close_code: int | None
    duration_seconds: float
    error: BaseException | None = None
    cancelled: bool = False


class ConnectionScope:
    def __init__(
        self,
        endpoint: EndpointInfo,
        handshake: Handshake,
        connection: Connection | None = None,
        *,
        outcome: ConnectionOutcome | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.handshake = handshake
        self.connection = connection
        self.outcome = outcome


class RequestScope:
    def __init__(
        self,
        request: RequestContext,
        endpoint: EndpointInfo | None = None,
        method: MethodDefinition | None = None,
        *,
        outcome: RequestOutcome | None = None,
    ) -> None:
        self.request = request
        self.endpoint = endpoint
        self.method = method
        self.outcome = outcome

    @property
    def metadata(self) -> Mapping[str, str] | None:
        return self.request.metadata


class StreamScope:
    def __init__(
        self,
        endpoint: StreamEndpointInfo,
        connection: Connection,
        outcome: StreamOutcome | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.connection = connection
        self.outcome = outcome


class Middleware:
    def connection(
        self,
        scope: ConnectionScope,  # noqa: ARG002 -- middleware overrides this hook
    ) -> AbstractAsyncContextManager[None]:
        return nullcontext()

    def request(
        self,
        scope: RequestScope,  # noqa: ARG002 -- middleware overrides this hook
    ) -> AbstractAsyncContextManager[None]:
        return nullcontext()

    def stream(
        self,
        scope: StreamScope,  # noqa: ARG002 -- middleware overrides this hook
    ) -> AbstractAsyncContextManager[None]:
        return nullcontext()

    async def connection_opened(self, connection: Connection) -> None:
        pass

    async def notification_sent(self, name: str, size: int) -> None:
        pass

    async def slow_consumer_closed(self, connection: Connection) -> None:
        pass

    async def stream_frame_sent(self, connection: Connection, size: int) -> None:
        pass

    async def stream_frame_received(self, connection: Connection, size: int) -> None:
        pass

    def _with_defaults(self, _installed: Middleware, /) -> Self:
        return self


@asynccontextmanager
async def middleware_scope(  # noqa: C901, PLR0912 -- follows one call from start to end
    middleware: Sequence[Middleware],
    kind: str,
    scope: ConnectionScope | RequestScope | StreamScope,
    *,
    on_error: Callable[[BaseException], None] | None = None,
) -> AsyncGenerator[None, None]:
    entered: list[AbstractAsyncContextManager[None]] = []
    error: BaseException | None = None
    started = time.perf_counter()
    try:
        for item in middleware:
            try:
                manager = getattr(item, kind)(scope)
                await manager.__aenter__()
            except Exception:
                logger.exception("WebSocket middleware %s enter failed", kind)
            else:
                entered.append(manager)
        yield
    except BaseException as caught:
        error = caught
        if on_error is not None:
            on_error(caught)
        raise
    finally:
        if scope.outcome is None:
            cancelled = isinstance(error, asyncio.CancelledError)
            duration_seconds = time.perf_counter() - started
            match scope:
                case RequestScope():
                    scope.outcome = RequestOutcome(
                        None, duration_seconds, error, cancelled
                    )
                case StreamScope():
                    scope.outcome = StreamOutcome(
                        scope.connection.close_code,
                        scope.connection.raw_close_code,
                        duration_seconds,
                        error,
                        cancelled,
                    )
                case ConnectionScope():
                    scope.outcome = ConnectionOutcome(
                        accepted=False,
                        close_code=None,
                        raw_close_code=None,
                        duration_seconds=duration_seconds,
                        error=error,
                        cancelled=cancelled,
                    )
        interrupted: BaseException | None = None
        for manager in reversed(entered):
            try:
                await manager.__aexit__(
                    None if error is None else type(error),
                    error,
                    None if error is None else error.__traceback__,
                )
            except Exception:
                logger.exception("WebSocket middleware %s exit failed", kind)
            except BaseException as caught:  # noqa: BLE001 -- defer cancellation until every entered scope is cleaned up
                interrupted = caught
                if error is None and on_error is not None:
                    on_error(caught)
        if interrupted is not None and error is None:
            raise interrupted


class ServingState:
    def __init__(
        self,
        scope: ConnectionScope,
        socket: WebSocketConnection,
        middleware: tuple[Middleware, ...],
        *,
        activity: NotifyActivity | None,
    ) -> None:
        self.scope = scope
        self.socket = socket
        self.middleware = middleware
        self.activity = activity
        self._started_at = time.perf_counter()
        self.error: BaseException | None = None
        self.denial: tuple[int, str] | None = None
        self.accepted_at: float | None = None
        self.cancelled = False

    def record_error(self, error: BaseException) -> None:
        if isinstance(error, asyncio.CancelledError):
            self.cancelled = True
        if (
            self.error is None or isinstance(self.error, asyncio.CancelledError)
        ) and not isinstance(error, Disconnect):
            self.error = error

    def finish(self) -> None:
        connection = self.scope.connection
        finished = time.perf_counter()
        status, code = (None, None) if self.denial is None else self.denial
        accepted_duration_seconds = (
            None if self.accepted_at is None else finished - self.accepted_at
        )
        self.scope.outcome = ConnectionOutcome(
            accepted=self.accepted_at is not None,
            status=status,
            code=code,
            close_code=None if connection is None else connection.close_code,
            raw_close_code=None if connection is None else connection.raw_close_code,
            duration_seconds=finished - self._started_at,
            error=self.error,
            cancelled=self.cancelled,
            accepted_duration_seconds=accepted_duration_seconds,
        )


_serving: ContextVar[ServingState | None] = ContextVar(
    "fastapi_canon.websockets.serving", default=None
)


def current_serving() -> ServingState | None:
    return _serving.get()


def record_error(error: BaseException) -> None:
    state = _serving.get()
    if state is not None:
        state.record_error(error)


def _configured_middleware(
    declared: Middleware, defaults: Sequence[Middleware]
) -> Middleware:
    for installed in defaults:
        if isinstance(declared, type(installed)):
            return declared._with_defaults(installed)
    return declared


@asynccontextmanager
async def serving_scope(
    endpoint: ServedEndpoint,
    socket: WebSocketConnection,
    *,
    defaults: Sequence[Middleware] = (),
) -> AsyncGenerator[ServingState | None, None]:
    declared = endpoint.middleware
    automatic = (
        item
        for item in defaults
        if not any(isinstance(explicit, type(item)) for explicit in declared)
    )
    chain = (*(_configured_middleware(item, defaults) for item in declared), *automatic)
    state = (
        ServingState(
            ConnectionScope(endpoint, socket.handshake),
            socket,
            chain,
            activity=activity_for(chain),
        )
        if chain
        else None
    )
    token = _serving.set(state)
    try:
        async with (
            nullcontext() if state is None else _connection_middleware(state, chain)
        ):
            yield state
    finally:
        _serving.reset(token)


@asynccontextmanager
async def stream_scope(
    scope: StreamScope, middleware: Sequence[Middleware]
) -> AsyncGenerator[None, None]:
    started = time.perf_counter()
    async with middleware_scope(middleware, "stream", scope):
        try:
            yield
        except BaseException as error:
            record_error(error)
            raise
        finally:
            state = _serving.get()
            outcome_error = None if state is None else state.error
            scope.outcome = StreamOutcome(
                close_code=scope.connection.close_code,
                raw_close_code=scope.connection.raw_close_code,
                duration_seconds=time.perf_counter() - started,
                error=outcome_error,
                cancelled=state is not None and state.cancelled,
            )


@asynccontextmanager
async def _connection_middleware(
    state: ServingState, middleware: Sequence[Middleware]
) -> AsyncGenerator[None, None]:
    async with middleware_scope(middleware, "connection", state.scope):
        try:
            yield
        except BaseException as error:
            record_error(error)
            raise
        finally:
            state.finish()
