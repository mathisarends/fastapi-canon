import asyncio
from collections.abc import AsyncGenerator, Callable, Generator, Mapping
from contextlib import asynccontextmanager, contextmanager, nullcontext
from contextvars import ContextVar
from copy import copy
from typing import Self, override

from fastapi_canon.errors import MissingDependencyError

try:
    from opentelemetry import context, metrics as otel_metrics, propagate, trace
    from opentelemetry.baggage.propagation import W3CBaggagePropagator
    from opentelemetry.metrics import MeterProvider
    from opentelemetry.trace import (
        Link,
        Span,
        SpanContext,
        SpanKind,
        StatusCode,
        TracerProvider,
    )
    from opentelemetry.trace.propagation.tracecontext import (
        TraceContextTextMapPropagator,
    )
except ImportError as error:
    raise MissingDependencyError(
        "WebSocket OpenTelemetry middleware requires the 'otel' extra; "
        "install fastapi-canon[otel]",
        name="opentelemetry",
    ) from error

from fastapi_canon.websockets.connection import (
    Connection,
    ConnectionClose,
)
from fastapi_canon.websockets.envelopes import CallFailure
from fastapi_canon.websockets.middleware import (
    ConnectionScope,
    Middleware,
    RequestScope,
    StreamScope,
    current_serving,
)

type TelemetryExclude = Callable[[ConnectionScope | RequestScope], bool]
type _Attributes = dict[str, str | bool]

_REGULAR_CLOSES = (
    None,
    ConnectionClose.NORMAL,
    ConnectionClose.SHUTDOWN,
    ConnectionClose.SERVICE_RESTART,
)
_TRACE_CONTEXT = TraceContextTextMapPropagator()
_BAGGAGE = W3CBaggagePropagator()


def _remote_context(
    carrier: Mapping[str, str], *, include_baggage: bool
) -> context.Context:
    parent = _TRACE_CONTEXT.extract(dict(carrier), context=context.Context())
    if include_baggage:
        parent = _BAGGAGE.extract(dict(carrier), context=parent)
    return parent


@contextmanager
def _attached_context(parent: context.Context | None) -> Generator[None, None, None]:
    token = None if parent is None else context.attach(parent)
    try:
        yield
    finally:
        if token is not None:
            context.detach(token)


class _Instruments:
    def __init__(self, meter_provider: MeterProvider | None) -> None:
        meter = otel_metrics.get_meter(
            "fastapi_canon.websockets", meter_provider=meter_provider
        )
        self.requests = meter.create_counter("canon.websocket.calls", unit="{call}")
        self.active_requests = meter.create_up_down_counter(
            "canon.websocket.calls.active", unit="{call}"
        )
        self.request_duration = meter.create_histogram(
            "canon.websocket.calls.duration", unit="s"
        )
        self.connections = meter.create_counter(
            "canon.websocket.connections", unit="{connection}"
        )
        self.active_connections = meter.create_up_down_counter(
            "canon.websocket.connections.active", unit="{connection}"
        )
        self.connection_duration = meter.create_histogram(
            "canon.websocket.connections.duration", unit="s"
        )
        self.streams = meter.create_counter("canon.websocket.streams", unit="{stream}")
        self.active_streams = meter.create_up_down_counter(
            "canon.websocket.streams.active", unit="{stream}"
        )
        self.stream_duration = meter.create_histogram(
            "canon.websocket.streams.duration", unit="s"
        )
        self._frames = meter.create_counter(
            "canon.websocket.stream.frames", unit="{frame}"
        )
        self._bytes = meter.create_counter("canon.websocket.stream.bytes", unit="By")
        self._notifications = meter.create_counter(
            "canon.websocket.notifications", unit="{notification}"
        )
        self._slow_consumers = meter.create_counter(
            "canon.websocket.slow_consumers", unit="{connection}"
        )

    def opened(self, attributes: _Attributes) -> None:
        self.active_connections.add(1, attributes)
        self.connections.add(1, {**attributes, "canon.websocket.outcome": "accepted"})

    def frame(self, attributes: _Attributes, size: int) -> None:
        self._frames.add(1, attributes)
        self._bytes.add(size, attributes)

    def notification(self, name: str) -> None:
        self._notifications.add(1, {"rpc.method": name})

    def slow_consumer(self, attributes: _Attributes) -> None:
        self._slow_consumers.add(1, attributes)


class WebSocketTelemetry(Middleware):
    def __init__(
        self,
        *,
        tracing: bool = True,
        metrics: bool = True,
        connection_spans: bool = False,
        propagate_baggage: bool = False,
        record_exceptions: bool = False,
        tracer_provider: TracerProvider | None = None,
        meter_provider: MeterProvider | None = None,
        exclude: TelemetryExclude | None = None,
    ) -> None:
        self._tracing = tracing
        self._metrics = metrics
        self._connection_spans = connection_spans
        self._propagate_baggage = propagate_baggage
        self._connection_span: ContextVar[SpanContext | None] = ContextVar(
            "canon.websocket.otel.connection_span", default=None
        )
        self._record_exceptions = record_exceptions
        self._exclude = exclude
        self._excluded: ContextVar[bool] = ContextVar(
            "canon.websocket.otel.exclude", default=False
        )
        self._tracer = trace.get_tracer(
            "fastapi_canon.websockets", tracer_provider=tracer_provider
        )
        self._instruments = _Instruments(meter_provider)
        self._inherit_tracer = tracer_provider is None
        self._inherit_meter = meter_provider is None

    @override
    def _with_defaults(self, installed: Middleware, /) -> Self:
        if not isinstance(installed, WebSocketTelemetry):
            return self
        bound = copy(self)
        if self._inherit_tracer:
            bound._tracer = installed._tracer
            bound._tracing = self._tracing and installed._tracing
        if self._inherit_meter:
            bound._instruments = installed._instruments
            bound._metrics = self._metrics and installed._metrics
        return bound

    @contextmanager
    def _span(
        self,
        name: str,
        kind: SpanKind,
        attributes: _Attributes,
        *,
        parent: context.Context | None = None,
        links: tuple[Link, ...] = (),
    ) -> Generator[Span | None, None, None]:
        if not self._tracing:
            with _attached_context(parent):
                yield None
            return
        with (
            _attached_context(parent),
            self._tracer.start_as_current_span(
                name,
                kind=kind,
                attributes=attributes,
                context=parent,
                links=links,
                record_exception=False,
                set_status_on_exception=False,
            ) as span,
        ):
            yield span

    def _finish(
        self,
        span: Span | None,
        error: BaseException | None,
        *,
        cancelled: bool,
        error_type: str | None,
    ) -> None:
        if span is None:
            return
        if cancelled:
            span.set_attribute("canon.websocket.cancelled", cancelled)
        if error_type is not None or (
            error is not None and not isinstance(error, asyncio.CancelledError)
        ):
            span.set_status(StatusCode.ERROR)
            span.set_attribute("error.type", error_type or type(error).__qualname__)
            if self._record_exceptions and error is not None:
                span.record_exception(error)

    @asynccontextmanager
    async def connection(self, scope: ConnectionScope) -> AsyncGenerator[None, None]:  # noqa: C901, PLR0912 -- follows one call from start to end
        excluded = self._exclude is not None and self._exclude(scope)
        exclusion = self._excluded.set(excluded)
        attached = None
        try:
            if excluded:
                yield
                return
            parent = context.get_current()
            if not trace.get_current_span().get_span_context().is_valid:
                headers = {k.lower(): v for k, v in scope.handshake.headers.items()}
                if not self._propagate_baggage:
                    headers.pop("baggage", None)
                parent = propagate.extract(headers)
            attached = context.attach(parent)
            attributes = _endpoint_attributes(scope)
            manager = (
                self._span(f"WS {scope.endpoint.path}", SpanKind.SERVER, attributes)
                if self._connection_spans
                else nullcontext(None)
            )
            with manager as span:
                connection_token = self._connection_span.set(
                    trace.get_current_span().get_span_context()
                )
                try:
                    yield
                finally:
                    self._connection_span.reset(connection_token)
                    outcome = scope.outcome
                    if outcome is not None:
                        error_type = outcome.code or _close_error(outcome.close_code)
                        self._finish(
                            span,
                            outcome.error,
                            cancelled=outcome.cancelled,
                            error_type=error_type,
                        )
                        if outcome.code is not None:
                            outcome_name = outcome.code
                        elif outcome.accepted:
                            outcome_name = "accepted"
                        else:
                            outcome_name = "failed"
                        result = {
                            **attributes,
                            "canon.websocket.outcome": outcome_name,
                        }
                        if self._metrics:
                            if not outcome.accepted:
                                self._instruments.connections.add(1, result)
                            if outcome.accepted:
                                self._instruments.active_connections.add(-1, attributes)
                                self._instruments.connection_duration.record(
                                    outcome.accepted_duration_seconds or 0.0,
                                    _close_attributes(result, outcome.close_code),
                                )
        finally:
            if attached is not None:
                context.detach(attached)
            self._excluded.reset(exclusion)

    @asynccontextmanager
    async def request(self, scope: RequestScope) -> AsyncGenerator[None, None]:  # noqa: C901, PLR0912 -- follows one call from start to end
        if self._excluded.get() or (self._exclude is not None and self._exclude(scope)):
            yield
            return
        attributes: _Attributes = {
            "rpc.system.name": "jsonrpc",
            "jsonrpc.protocol.version": "2.0",
            "canon.websocket.notification": scope.request.notification,
        }
        name = "jsonrpc"
        if scope.method is not None:
            name = scope.method.name
            attributes["rpc.method"] = name
        if scope.endpoint is not None:
            attributes.update(_endpoint_attributes(scope))
        if self._metrics:
            self._instruments.active_requests.add(1, attributes)
        parent = None
        links: tuple[Link, ...] = ()
        if scope.metadata is not None:
            parent = _remote_context(
                scope.metadata, include_baggage=self._propagate_baggage
            )
        elif scope.request.connection is not None:
            parent = trace.set_span_in_context(trace.INVALID_SPAN)
        connection_span = self._connection_span.get()
        if connection_span is not None and connection_span.is_valid:
            links = (Link(connection_span),)
        with self._span(
            name, SpanKind.SERVER, attributes, parent=parent, links=links
        ) as span:
            try:
                yield
            finally:
                if self._metrics:
                    self._instruments.active_requests.add(-1, attributes)
                outcome = scope.outcome
                if outcome is not None:
                    self._finish(
                        span,
                        outcome.error,
                        cancelled=outcome.cancelled,
                        error_type=outcome.code,
                    )
                    if span is not None and isinstance(outcome.response, CallFailure):
                        span.set_attribute(
                            "rpc.response.status_code", str(outcome.response.error.code)
                        )
                    if outcome.cancelled:
                        outcome_name = "cancelled"
                    elif outcome.error is not None or outcome.code is not None:
                        outcome_name = "error"
                    else:
                        outcome_name = "success"
                    result = {
                        **attributes,
                        "canon.websocket.outcome": outcome_name,
                    }
                    if self._metrics:
                        self._instruments.requests.add(1, result)
                        self._instruments.request_duration.record(
                            outcome.duration_seconds, result
                        )

    @asynccontextmanager
    async def stream(self, scope: StreamScope) -> AsyncGenerator[None, None]:
        if self._excluded.get():
            yield
            return
        attributes = _stream_attributes(scope)
        if self._metrics:
            self._instruments.active_streams.add(1, attributes)
        with self._span(
            scope.endpoint.stream.name, SpanKind.INTERNAL, attributes
        ) as span:
            try:
                yield
            finally:
                if self._metrics:
                    self._instruments.active_streams.add(-1, attributes)
                outcome = scope.outcome
                if outcome is not None:
                    self._finish(
                        span,
                        outcome.error,
                        cancelled=outcome.cancelled,
                        error_type=_close_error(outcome.close_code),
                    )
                    if self._metrics:
                        result = _close_attributes(attributes, outcome.close_code)
                        self._instruments.streams.add(1, result)
                        self._instruments.stream_duration.record(
                            outcome.duration_seconds, result
                        )

    @override
    async def connection_opened(self, connection: Connection) -> None:
        state = current_serving()
        if self._metrics and not self._excluded.get() and state is not None:
            attributes = _endpoint_attributes(state.scope)
            self._instruments.opened(attributes)

    @override
    async def stream_frame_sent(self, connection: Connection, size: int) -> None:
        await self._frame(size, "outbound")

    @override
    async def stream_frame_received(self, connection: Connection, size: int) -> None:
        await self._frame(size, "inbound")

    @override
    async def notification_sent(self, name: str, size: int) -> None:
        if self._metrics and not self._excluded.get():
            self._instruments.notification(name)

    @override
    async def slow_consumer_closed(self, connection: Connection) -> None:
        state = current_serving()
        if self._metrics and not self._excluded.get() and state is not None:
            self._instruments.slow_consumer(_endpoint_attributes(state.scope))

    async def _frame(self, size: int, direction: str) -> None:
        state = current_serving()
        if self._metrics and not self._excluded.get() and state is not None:
            attributes: _Attributes = {
                **_endpoint_attributes(state.scope),
                "canon.websocket.direction": direction,
            }
            self._instruments.frame(attributes, size)


def _stream_attributes(scope: StreamScope) -> _Attributes:
    return {
        **_endpoint_attributes(scope),
        "canon.websocket.stream": scope.endpoint.stream.name,
        "canon.websocket.stream.direction": scope.endpoint.stream.direction.value,
    }


def _endpoint_attributes(
    scope: ConnectionScope | RequestScope | StreamScope,
) -> _Attributes:
    endpoint = scope.endpoint
    if endpoint is None:
        return {}
    return {
        "canon.websocket.endpoint": endpoint.name,
        "canon.websocket.route": endpoint.path,
    }


def _close_error(close: ConnectionClose | None) -> str | None:
    return None if close in _REGULAR_CLOSES else close.value


def _close_attributes(
    attributes: _Attributes, close: ConnectionClose | None
) -> _Attributes:
    return {
        **attributes,
        "canon.websocket.close": "unknown" if close is None else close.value,
    }
