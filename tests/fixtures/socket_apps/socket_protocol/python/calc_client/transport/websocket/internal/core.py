import asyncio
import logging
import random
from collections import deque
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Iterable,
    Mapping,
)
from contextlib import AbstractAsyncContextManager, nullcontext, suppress
from copy import deepcopy
from math import isfinite
from time import perf_counter
from types import MappingProxyType
from typing import Any, Protocol, cast
from uuid import uuid4
from weakref import WeakValueDictionary

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from .errors import (
    WebSocketConnectionLostError,
    WebSocketError,
    WebSocketRequestTimeoutError,
    WebSocketResponseValidationError,
    WebSocketStreamValidationError,
    WebSocketTransportError,
    remote_error,
)
from .metadata import (
    WebSocketClientCall,
    WebSocketClientCallOutcome,
    WebSocketConnectionState,
    WebSocketRouteInfo,
    WebSocketStreamInfo,
    WebSocketStreamOverflowHandler,
)
from .transport import (
    ClientTransport,
    can_drop_payload,
    validate_request_metadata,
    validate_stream_options,
)

_STREAM_ENDED = object()
_STREAM_OPENED = object()
_CLIENT_CLOSED = object()
_CLOSE_CANCEL_TIMEOUT_SECONDS = 0.25


class _RequestState:
    def __init__(self) -> None:
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("WebSocket requests must run inside an asyncio task")
        self.task: asyncio.Task[Any] = task
        self.cancelling = task.cancelling()
        self.sent = False
        self.cleanup = False

    def normalize(self, error: BaseException) -> BaseException:
        if (
            isinstance(error, asyncio.CancelledError)
            and error.args
            and error.args[0] is _CLIENT_CLOSED
            and self.task.cancelling() == self.cancelling + 1
        ):
            self.task.uncancel()
            return WebSocketConnectionLostError(
                sent=self.sent, reason="The client was closed"
            )
        return error


class _Subscriber:
    """One consumer of a message stream."""

    def __init__(
        self, owner: "WebSocketClientCore", method: str, queue_size: int
    ) -> None:
        self.owner = owner
        self.method = method
        self.stream_id: str | None = None
        self.queue: asyncio.Queue[object] = asyncio.Queue(queue_size)
        self.dropped = 0
        self.terminal: object | None = None
        self.ready = asyncio.Event()

    async def next(self) -> object:
        while self.queue.empty():
            if self.terminal is not None:
                return self.terminal
            self.ready.clear()
            await self.ready.wait()
        return self.queue.get_nowait()

    def finish(self, terminal: object) -> None:
        if self.terminal is None:
            self.terminal = terminal
        self.ready.set()


class _EarlyMessages:
    """Bound messages that raced their own open response."""

    def __init__(self, capacity: int) -> None:
        self.values: deque[dict[str, Any]] = deque(maxlen=capacity)
        self.dropped = 0
        self.lost_terminal = False

    def append(self, message: dict[str, Any]) -> None:
        if len(self.values) == self.values.maxlen:
            self.dropped += 1
            if not can_drop_payload(self.values[0]):
                self.lost_terminal = True
        self.values.append(message)


class _StreamHub:
    """The active stream message pump and subscribers for one transport."""

    def __init__(self, transport: ClientTransport) -> None:
        self.transport = transport
        self.owners: set[WebSocketClientCore] = set()
        self.subscribers: list[_Subscriber] = []
        self.task: asyncio.Task[None] | None = None
        self.early: dict[tuple[str, str], _EarlyMessages] = {}

    def retire(self) -> None:
        key = id(self.transport)
        if _STREAM_HUBS.get(key) is self:
            del _STREAM_HUBS[key]
        for owner in self.owners:
            if owner._hubs.get(key) is self:
                del owner._hubs[key]
        self.owners.clear()

    def route(self, message: dict[str, Any], stream_id: str) -> _Subscriber | None:
        method = message.get("method")
        opening = []
        for subscriber in self.subscribers:
            if subscriber.method != method:
                continue
            if subscriber.stream_id == stream_id:
                return subscriber
            if subscriber.stream_id is None:
                opening.append(subscriber)
        if opening:
            key = (opening[0].method, stream_id)
            if key not in self.early:
                if sum(name == method for name, _ in self.early) >= len(opening):
                    return None
                capacity = max(item.queue.maxsize for item in opening)
                self.early[key] = _EarlyMessages(capacity)
            self.early[key].append(message)
        return None

    def discard_unclaimed(self, method: str) -> None:
        if self.early and not any(
            sub.method == method and sub.stream_id is None for sub in self.subscribers
        ):
            for key in tuple(self.early):
                if key[0] == method:
                    del self.early[key]


_STREAM_HUBS = WeakValueDictionary[int, _StreamHub]()


class WebSocketTransportSource(Protocol):
    """Resolves the transport for a named connection."""

    async def get(self, connection: str | None) -> ClientTransport: ...

    async def aclose(self) -> None: ...


class _StaticTransports:
    """The transports a caller passed in, keyed by connection."""

    def __init__[ConnectionT: str](
        self,
        transports: ClientTransport | Mapping[ConnectionT, ClientTransport],
    ) -> None:
        self._single = None if isinstance(transports, Mapping) else transports
        self._transports = (
            {str(connection): transport for connection, transport in transports.items()}
            if isinstance(transports, Mapping)
            else {}
        )

    async def get(self, connection: str | None) -> ClientTransport:
        if self._single is not None:
            return self._single
        if connection is not None:
            try:
                return self._transports[connection]
            except KeyError as error:
                raise WebSocketTransportError(
                    f"No transport is configured for connection {connection!r}"
                ) from error
        if len(self._transports) == 1:
            return next(iter(self._transports.values()))
        raise WebSocketTransportError(
            "The operation has no connection and cannot be dispatched across "
            "multiple transports"
        )

    async def aclose(self) -> None:
        transports = (
            (self._single,)
            if self._single is not None
            else tuple(dict.fromkeys(self._transports.values()))
        )
        await asyncio.gather(
            *(transport.aclose() for transport in transports), return_exceptions=True
        )


class WebSocketClientMiddleware(Protocol):
    def request(
        self, call: WebSocketClientCall
    ) -> AbstractAsyncContextManager[None]: ...


class _AttemptFailure(Exception):
    def __init__(self, error: Exception, retryable: bool) -> None:
        self.error = error
        self.retryable = retryable


class _StreamAck(BaseModel):
    stream_id: str = Field(alias="streamId")


class WebSocketStream[PayloadT]:
    """One message stream, with deterministic cleanup through ``async with``."""

    def __init__(
        self,
        values: AsyncGenerator[object, None],
        *,
        on_open: Callable[[], None],
        on_close: Callable[[], None],
    ) -> None:
        self._values = values
        self._opened = False
        self._closed = False
        self._entered = False
        self._pending: asyncio.Task[object] | None = None
        self._on_open: Callable[[], None] | None = on_open
        self._on_close: Callable[[], None] | None = on_close

    def __aiter__(self) -> "WebSocketStream[PayloadT]":
        return self

    async def __anext__(self) -> PayloadT:
        if self._closed:
            raise StopAsyncIteration
        await self._open()
        try:
            return cast(PayloadT, await self._next())
        except BaseException:
            self._finish()
            raise

    async def __aenter__(self) -> "WebSocketStream[PayloadT]":
        if self._entered or self._closed:
            raise RuntimeError("A message stream can only be entered once")
        self._entered = True
        await self._open()
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            pending = self._pending
            if pending is not None:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            await self._values.aclose()
        finally:
            self._finish()

    def _finish(self) -> None:
        self._closed = True
        self._on_open = None
        callback = self._on_close
        self._on_close = None
        if callback is not None:
            callback()

    async def _open(self) -> None:
        if not self._opened:
            callback = self._on_open
            self._on_open = None
            if callback is not None:
                callback()
            try:
                if await self._next() is not _STREAM_OPENED:
                    raise WebSocketTransportError("Invalid message stream opening")
                self._opened = True
            except BaseException:
                await self.aclose()
                raise

    async def _next(self) -> object:
        if self._pending is not None:
            raise RuntimeError(
                "Concurrent reads on one message stream are not supported"
            )
        self._pending = asyncio.create_task(anext(self._values))
        try:
            return await self._pending
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if self._closed and task is not None and not task.cancelling():
                raise StopAsyncIteration from None
            raise
        finally:
            self._pending = None


class WebSocketClientCore:
    def __init__[ConnectionT: str](
        self,
        transports: ClientTransport
        | Mapping[ConnectionT, ClientTransport]
        | WebSocketTransportSource,
        *,
        close_transport: bool = True,
        middleware: Iterable[WebSocketClientMiddleware] = (),
        supports_metadata: bool = False,
        stream_opener: Any = None,
        socket_opener: Any = None,
        variables: Mapping[str, object] | None = None,
        stream_queue_size: int = 100,
        stream_overflow: str = "error",
        on_stream_overflow: WebSocketStreamOverflowHandler | None = None,
        retry_attempts: int = 0,
        retry_attempt_timeout_seconds: float | None = None,
    ) -> None:
        validate_stream_options(stream_queue_size, stream_overflow)
        self._stream_overflow = stream_overflow
        if type(retry_attempts) is not int or retry_attempts < 0:
            raise ValueError("retry_attempts must be a nonnegative integer")
        if retry_attempt_timeout_seconds is not None and (
            isinstance(retry_attempt_timeout_seconds, bool)
            or not isfinite(retry_attempt_timeout_seconds)
            or retry_attempt_timeout_seconds <= 0
        ):
            raise ValueError(
                "retry_attempt_timeout_seconds must be finite and positive or None"
            )
        self._retry_attempts = retry_attempts
        self._retry_attempt_timeout_seconds = retry_attempt_timeout_seconds
        self._source: WebSocketTransportSource
        if isinstance(transports, Mapping) or hasattr(transports, "request"):
            static = cast(
                ClientTransport | Mapping[ConnectionT, ClientTransport], transports
            )
            self._source = _StaticTransports(static)
        else:
            self._source = transports
        self._close_transport = close_transport
        self._middleware = tuple(middleware)
        self._supports_metadata = supports_metadata
        self.stream_opener = stream_opener
        self.socket_opener = socket_opener
        self.variables = MappingProxyType(dict(variables or {}))
        self._closed = False
        self._closing = asyncio.Event()
        self._active_requests: dict[asyncio.Task[Any], list[_RequestState]] = {}
        self._dropped_stream_messages = 0
        self._on_stream_overflow = on_stream_overflow
        self._overflow_callback_failed = False
        self._hubs: dict[int, _StreamHub] = {}
        self._message_streams: set[WebSocketStream[Any]] = set()
        self._stream_queue_size = stream_queue_size
        self._closed_future: asyncio.Future[BaseException | None] | None = None
        self._source_closed: asyncio.Future[BaseException | None] | None = None

    @property
    def closed(self) -> asyncio.Future[BaseException | None]:
        if self._closed_future is None:
            self._closed_future = asyncio.get_running_loop().create_future()
            source_closed = getattr(self._source, "closed", None)
            if isinstance(source_closed, asyncio.Future):
                self._source_closed = source_closed
                source_closed.add_done_callback(self._source_finished)
        if self._source_closed is not None and self._source_closed.done():
            self._source_finished(self._source_closed)
        return self._closed_future

    def _source_finished(self, future: asyncio.Future[BaseException | None]) -> None:
        if self._closed_future is not None and not self._closed_future.done():
            self._closed_future.set_result(future.result())

    @property
    def state(self) -> WebSocketConnectionState:
        if self._closed:
            return WebSocketConnectionState.CLOSED
        return getattr(self._source, "state", WebSocketConnectionState.CONNECTED)

    @property
    def states(self) -> Mapping[str, WebSocketConnectionState]:
        return getattr(self._source, "states", MappingProxyType({}))

    @property
    def dropped_stream_messages(self) -> int:
        return self._dropped_stream_messages

    async def request[ParamsT: BaseModel, ResultT](
        self,
        route: WebSocketRouteInfo[ParamsT | None, ResultT],
        *,
        params: ParamsT | None = None,
    ) -> ResultT:
        payload = (
            None
            if params is None
            else params.model_dump(mode="json", by_alias=True, exclude_unset=True)
        )
        timeout = getattr(self._source, "request_timeout_seconds", None)
        waiting = asyncio.timeout(timeout)
        call_id = str(uuid4()) if self._middleware else ""
        timeout_error = WebSocketRequestTimeoutError(route.method, timeout)
        try:
            async with waiting:
                for attempt in range(1, self._retry_attempts + 2):
                    try:
                        result: ResultT = await self._request_attempt(
                            route,
                            payload,
                            attempt,
                            call_id,
                            logical_timeout=(waiting, timeout_error),
                        )
                        break
                    except (
                        WebSocketConnectionLostError,
                        WebSocketRequestTimeoutError,
                        _AttemptFailure,
                    ) as failure:
                        error = (
                            failure.error
                            if isinstance(failure, _AttemptFailure)
                            else failure
                        )
                        if (
                            self._closed
                            or (
                                isinstance(failure, _AttemptFailure)
                                and not failure.retryable
                            )
                            or attempt > self._retry_attempts
                            or not (
                                (
                                    isinstance(error, WebSocketConnectionLostError)
                                    and not error.sent
                                )
                                or route.idempotent
                            )
                        ):
                            raise error from error.__cause__
                        delay = getattr(
                            self._source,
                            "retry_delay_seconds",
                            self._retry_delay_seconds,
                        )(attempt)
                        with suppress(TimeoutError):
                            await asyncio.wait_for(self._closing.wait(), timeout=delay)
                        if self._closed:
                            raise WebSocketConnectionLostError(
                                sent=False, reason="The client was closed"
                            ) from None
        except TimeoutError:
            if not waiting.expired():
                raise
            raise timeout_error from None
        return result

    @staticmethod
    def _retry_delay_seconds(retry: int) -> float:
        return random.random() * min(0.25 * 2.0 ** min(retry - 1, 30), 5.0)

    async def _request_attempt(
        self,
        route: WebSocketRouteInfo[Any, Any],
        payload: Any,
        attempt: int,
        call_id: str,
        transport: ClientTransport | None = None,
        logical_timeout: tuple[asyncio.Timeout, WebSocketRequestTimeoutError]
        | None = None,
    ) -> Any:
        cleanup = transport is not None and route.method.endswith(".cancel")
        if self._closed and not cleanup:
            raise WebSocketConnectionLostError(
                sent=False, reason="The client was closed"
            )
        state = _RequestState()
        state.cleanup = cleanup
        task = state.task
        self._active_requests.setdefault(task, []).append(state)
        try:
            if not self._middleware:
                return await self._invoke_attempt(route, payload, transport, state)
            return await self._instrumented_attempt(
                route, payload, attempt, call_id, transport, logical_timeout, state
            )
        except BaseException as error:
            normalized = state.normalize(error)
            if normalized is not error:
                raise normalized from None
            if transport is not None and isinstance(error, _AttemptFailure):
                raise error.error from error.error.__cause__
            if transport is None and isinstance(
                error, (WebSocketConnectionLostError, WebSocketRequestTimeoutError)
            ):
                raise _AttemptFailure(error, False) from error
            raise
        finally:
            self._active_requests[task].pop()
            if not self._active_requests[task]:
                del self._active_requests[task]

    async def _invoke_attempt(
        self,
        route: WebSocketRouteInfo[Any, Any],
        payload: Any,
        transport: ClientTransport | None,
        state: _RequestState,
        call: WebSocketClientCall | None = None,
    ) -> Any:
        params = payload if call is None else call.params
        if route.params_adapter is not None:
            params = route.params_adapter.validate_python(params)
            if isinstance(params, BaseModel):
                params = params.model_dump(
                    mode="json", by_alias=True, exclude_unset=True
                )
        elif call is None and self._retry_attempts:
            params = deepcopy(params)
        metadata = None if call is None else validate_request_metadata(call.metadata)
        if metadata and not self._supports_metadata:
            raise ValueError("The contract does not support request metadata")
        waiting = (
            asyncio.timeout(self._retry_attempt_timeout_seconds)
            if self._retry_attempt_timeout_seconds is not None
            else None
        )
        try:
            async with waiting if waiting is not None else nullcontext():
                live = transport or await self._transport_for(
                    route.connection if call is None else call.connection
                )
                if self._closed and not state.cleanup:
                    raise WebSocketConnectionLostError(
                        sent=False, reason="The client was closed"
                    )
                if call is not None:
                    call.transport = live
                state.sent = True
                raw = await live.request(
                    route.method,
                    cast("dict[str, Any] | None", params),
                    metadata=metadata or None,
                )
        except TimeoutError:
            if waiting is None or not waiting.expired():
                raise
            raise _AttemptFailure(
                WebSocketRequestTimeoutError(
                    route.method, self._retry_attempt_timeout_seconds
                ),
                True,
            ) from None
        except (WebSocketConnectionLostError, WebSocketRequestTimeoutError) as error:
            raise _AttemptFailure(error, True) from error
        try:
            return route.result_adapter.validate_python(raw)
        except ValidationError as error:
            raise WebSocketResponseValidationError(route.method, error) from error

    async def _instrumented_attempt(
        self,
        route: WebSocketRouteInfo[Any, Any],
        payload: Any,
        attempt: int,
        call_id: str,
        transport: ClientTransport | None,
        logical_timeout: tuple[asyncio.Timeout, WebSocketRequestTimeoutError] | None,
        state: _RequestState,
    ) -> Any:
        call = WebSocketClientCall(
            route, deepcopy(payload), attempt, call_id, route.connection, transport
        )
        started = perf_counter()
        managers = []
        error: BaseException | None = None
        traceback = None
        retryable = False
        value = None
        try:
            for middleware in self._middleware:
                manager = middleware.request(call)
                await manager.__aenter__()
                managers.append(manager)
            value = await self._invoke_attempt(route, payload, transport, state, call)
        except _AttemptFailure as failure:
            error = failure.error
            traceback = error.__traceback__
            retryable = failure.retryable
        except BaseException as failure:  # noqa: BLE001 -- attempt failures are normalized for retries and middleware
            error = state.normalize(failure)
            traceback = error.__traceback__
        observed_error = error
        if (
            isinstance(error, asyncio.CancelledError)
            and logical_timeout is not None
            and logical_timeout[0].expired()
        ):
            observed_error = logical_timeout[1]
        call.outcome = WebSocketClientCallOutcome(
            value if error is None else None, observed_error, perf_counter() - started
        )
        for manager in reversed(managers):
            try:
                await manager.__aexit__(
                    type(error) if error is not None else None, error, traceback
                )
            except BaseException as teardown:
                teardown = state.normalize(teardown)
                if error is not None:
                    logging.getLogger(__name__).error(
                        "WebSocket client middleware cleanup failed", exc_info=teardown
                    )
                else:
                    error, traceback = teardown, teardown.__traceback__
                    retryable = False
                    call.outcome.error = teardown
                    call.outcome.result = None
        if error is not None:
            if transport is None and isinstance(
                error, (WebSocketConnectionLostError, WebSocketRequestTimeoutError)
            ):
                raise _AttemptFailure(error, retryable) from error
            raise error.with_traceback(traceback)
        return value

    def open_message_stream[PayloadT](
        self,
        route: WebSocketStreamInfo[PayloadT],
        *,
        params: BaseModel | None = None,
        on_reopen: Callable[[], Awaitable[None] | None] | None = None,
    ) -> WebSocketStream[PayloadT]:
        stream: WebSocketStream[PayloadT] = WebSocketStream(
            self._stream_values(route, params, on_reopen),
            on_open=lambda: self._message_streams.add(stream),
            on_close=lambda: self._message_streams.discard(stream),
        )
        return stream

    async def _stream_values[PayloadT](
        self,
        route: WebSocketStreamInfo[PayloadT],
        params: BaseModel | None,
        on_reopen: Callable[[], Awaitable[None] | None] | None,
    ) -> AsyncGenerator[object, None]:
        payload = (
            None
            if params is None
            else params.model_dump(mode="json", by_alias=True, exclude_unset=True)
        )
        if self._closing.is_set():
            raise WebSocketConnectionLostError(
                sent=False, reason="The WebSocket client is closed"
            )
        subscriber = _Subscriber(self, route.method, self._stream_queue_size)
        opened = False
        while not self._closing.is_set():
            transport = await self._stream_transport(route.connection)
            if transport is None:
                return
            key = id(transport)
            hub = _STREAM_HUBS.get(key)
            if hub is None:
                start_stream_messages = getattr(
                    transport, "start_stream_messages", None
                )
                if start_stream_messages is not None:
                    start_stream_messages()
                hub = _StreamHub(transport)
                _STREAM_HUBS[key] = hub
            self._hubs[key] = hub
            hub.owners.add(self)
            subscriber.terminal = None
            subscriber.stream_id = None
            hub.subscribers.append(subscriber)
            if hub.task is None:
                hub.task = asyncio.create_task(self._pump_stream_messages(hub))
            subscription_id: str | None = None
            try:
                result = await self._request_attempt(
                    WebSocketRouteInfo(
                        method=f"{route.method}.open",
                        connection=route.connection,
                        result_adapter=TypeAdapter(_StreamAck),
                    ),
                    payload,
                    1,
                    str(uuid4()),
                    transport,
                )
                subscription_id = result.stream_id
                subscriber.stream_id = subscription_id
                early = hub.early.pop((route.method, result.stream_id), None)
                hub.discard_unclaimed(route.method)
                if early is not None:
                    for _ in range(early.dropped):
                        if not self._allow_drop(subscriber, not early.lost_terminal):
                            break
                    else:
                        for message in early.values:
                            if not self._deliver(subscriber, message):
                                break
                if not opened:
                    opened = True
                    yield _STREAM_OPENED
                elif on_reopen is not None:
                    refreshing = on_reopen()
                    if refreshing is not None:
                        await refreshing
                while True:
                    item = await subscriber.next()
                    if self._closed:
                        return
                    if item is _STREAM_ENDED:
                        raise WebSocketTransportError(
                            "Message stream ended without completion"
                        )
                    if isinstance(item, BaseException):
                        if isinstance(item, WebSocketError):
                            raise item
                        raise WebSocketTransportError(
                            "The message stream failed"
                        ) from item
                    assert isinstance(item, dict)
                    values = item.get("params")
                    if (
                        not isinstance(values, dict)
                        or values.get("streamId") != subscription_id
                    ):
                        continue
                    if values.get("complete") is True:
                        return
                    if "error" in values:
                        error = values["error"]
                        if (
                            not isinstance(error, dict)
                            or not isinstance(error.get("code"), int)
                            or not isinstance(error.get("message"), str)
                        ):
                            raise WebSocketTransportError(
                                "Invalid message stream error"
                            )
                        data = error.get("data", {})
                        if not isinstance(data, dict) or not (
                            isinstance(data.get("code"), str) or "problem" in data
                        ):
                            raise WebSocketTransportError(
                                "Invalid message stream error data"
                            )
                        factory = route.error_mapper or remote_error
                        raise factory(
                            error["code"],
                            data.get("code", ""),
                            error["message"],
                            data.get("details"),
                            data.get("problem"),
                        )
                    if "payload" not in values:
                        raise WebSocketTransportError("Stream message has no payload")
                    try:
                        yield route.payload_adapter.validate_python(values["payload"])
                    except ValidationError as error:
                        raise WebSocketStreamValidationError(
                            route.method, error
                        ) from error
            except Exception as error:
                if (
                    isinstance(error, WebSocketTransportError)
                    and error.code == "stream_overflow"
                ):
                    raise
                closed = getattr(transport, "closed", None)
                if not (
                    getattr(self._source, "reconnect", False)
                    and not self._closed
                    and isinstance(closed, asyncio.Future)
                    and closed.done()
                    and closed.result() is not None
                ):
                    raise
            finally:
                subscriber.finish(_STREAM_ENDED)
                try:
                    if subscription_id is not None:
                        await self._cancel_subscription(
                            route, subscription_id, transport
                        )
                finally:
                    hub.subscribers.remove(subscriber)
                    hub.discard_unclaimed(route.method)

    async def _cancel_subscription(
        self,
        route: WebSocketStreamInfo[Any],
        subscription_id: str,
        transport: ClientTransport,
    ) -> None:
        closing = self._closing.is_set()
        if closing and self._close_transport:
            return
        timeout = _CLOSE_CANCEL_TIMEOUT_SECONDS if closing else None
        with suppress(Exception):
            async with asyncio.timeout(timeout):
                await self._request_attempt(
                    WebSocketRouteInfo(
                        method=f"{route.method}.cancel",
                        connection=route.connection,
                        result_adapter=TypeAdapter(Any),
                    ),
                    {"streamId": subscription_id},
                    1,
                    str(uuid4()),
                    transport,
                )

    async def _stream_transport(self, connection: str | None) -> ClientTransport | None:
        opening = asyncio.create_task(self._transport_for(connection))
        closing = asyncio.create_task(self._closing.wait())
        try:
            await asyncio.wait((opening, closing), return_when=asyncio.FIRST_COMPLETED)
            if self._closed:
                return None
            return await opening
        finally:
            for task in (opening, closing):
                task.cancel()
            await asyncio.gather(opening, closing, return_exceptions=True)

    def _overflow(self, subscriber: _Subscriber) -> None:
        subscriber.dropped += 1
        self._dropped_stream_messages += 1
        if self._on_stream_overflow is not None:
            try:
                self._on_stream_overflow(
                    subscriber.method, subscriber.dropped, "subscriber"
                )
            except Exception:
                if not self._overflow_callback_failed:
                    logging.getLogger(__name__).exception(
                        "WebSocket overflow callback failed"
                    )
                    self._overflow_callback_failed = True

    def _allow_drop(self, subscriber: _Subscriber, payload: bool) -> bool:
        self._overflow(subscriber)
        if self._stream_overflow == "drop_oldest" and payload:
            return True
        while not subscriber.queue.empty():
            subscriber.queue.get_nowait()
        subscriber.finish(
            WebSocketTransportError(
                "Message stream consumer queue overflowed",
                code="stream_overflow",
            )
        )
        return False

    def _deliver(self, subscriber: _Subscriber, message: dict[str, Any]) -> bool:
        if subscriber.queue.full():
            oldest = subscriber.queue.get_nowait()
            if not self._allow_drop(subscriber, can_drop_payload(oldest)):
                return False
        subscriber.queue.put_nowait(message)
        subscriber.ready.set()
        return True

    @staticmethod
    async def _pump_stream_messages(hub: _StreamHub) -> None:
        terminal: object = _STREAM_ENDED
        try:
            async for message in hub.transport.stream_messages():
                values = message.get("params")
                if not isinstance(values, dict) or not isinstance(
                    values.get("streamId"), str
                ):
                    continue
                subscriber = hub.route(message, values["streamId"])
                if subscriber is not None and subscriber.terminal is None:
                    if subscriber.queue.full():
                        await asyncio.sleep(0)
                    if subscriber in hub.subscribers:
                        subscriber.owner._deliver(subscriber, message)
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            raise
        except BaseException as error:  # noqa: BLE001 -- receive failures terminate every subscriber
            terminal = (
                error
                if isinstance(error, WebSocketError)
                else WebSocketConnectionLostError.from_exception(error, sent=False)
            )
        finally:
            for subscriber in tuple(hub.subscribers):
                subscriber.finish(terminal)
            hub.retire()

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._closing.set()
        current = asyncio.current_task()
        for task, states in tuple(self._active_requests.items()):
            if task is not current and task.cancelling() == states[-1].cancelling:
                task.cancel(_CLIENT_CLOSED)
        await asyncio.gather(
            *(stream.aclose() for stream in tuple(self._message_streams)),
            return_exceptions=True,
        )
        tasks = []
        for hub in tuple(self._hubs.values()):
            hub.owners.discard(self)
            if not hub.owners:
                hub.retire()
                if hub.task is not None:
                    hub.task.cancel()
                    tasks.append(hub.task)
        self._hubs.clear()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        try:
            if self._close_transport:
                await self._source.aclose()
        finally:
            if not self.closed.done():
                self.closed.set_result(None)
            if self._source_closed is not None:
                self._source_closed.remove_done_callback(self._source_finished)

    async def _transport_for(self, connection: str | None) -> ClientTransport:
        if self._closed:
            raise WebSocketConnectionLostError(
                sent=False, reason="The WebSocket client is closed"
            )
        transport = await self._source.get(connection)
        if self._closed:
            raise WebSocketConnectionLostError(
                sent=False, reason="The WebSocket client is closed"
            )
        return transport
