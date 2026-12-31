import asyncio
import logging
import random
from collections.abc import Awaitable, Callable, Generator, Iterable, Mapping
from functools import partial
from math import isfinite
from types import MappingProxyType
from typing import Any, Protocol

from automation_client.transport.auth import AuthContext, AuthSession
from automation_client.transport.problem import ApiError

from .errors import (
    WebSocketConnectError,
    WebSocketConnectionLostError,
    WebSocketTransportError,
)
from .metadata import WebSocketConnectionState
from .transport import ClientTransport, validate_stream_options


async def with_renewal_errors[T](pending: Awaitable[T]) -> T:
    try:
        return await pending
    except ApiError as error:
        if error.renewal not in ("failed", "rejected"):
            raise
        failure = WebSocketConnectError(
            error.message, permanent=error.renewal == "rejected", status=error.status
        )
        failure.code = error.code
        failure.renewal = error.renewal
        raise failure from error.__cause__


class _Closable(Protocol):
    async def aclose(self) -> None: ...


class _ConnectionEndpoint[ConnectionT: str](Protocol):
    @property
    def connection(self) -> ConnectionT: ...

    @property
    def url(self) -> str: ...

    @property
    def subprotocols(self) -> tuple[str, ...]: ...


class _TransportFactory(Protocol):
    def __call__(
        self,
        url: str,
        /,
        *,
        subprotocols: tuple[str, ...],
        request_timeout_seconds: float | None,
        stream_queue_size: int,
        stream_overflow: str,
    ) -> Awaitable[tuple[ClientTransport, int]]: ...


class WebSocketTransportPool[ConnectionT: str]:
    """Shared connection attempts and proactive recovery per configured connection."""

    def __init__(
        self,
        *,
        endpoints: Iterable[_ConnectionEndpoint[ConnectionT]],
        transport_factory: _TransportFactory,
        auth: AuthSession | None = None,
        request_timeout_seconds: float | None = 30.0,
        stream_queue_size: int = 100,
        stream_overflow: str = "error",
        reconnect: bool = False,
        lazy: bool = False,
        reconnect_initial_delay_seconds: float = 0.25,
        reconnect_max_delay_seconds: float = 5.0,
        reconnect_max_attempts: int | None = None,
        reconnect_should_retry: Callable[[Exception], bool] | None = None,
        reconnect_random: Callable[[], float] | None = None,
        on_state_change: Callable[
            [ConnectionT, WebSocketConnectionState, BaseException | None], None
        ]
        | None = None,
    ) -> None:
        if (
            not isfinite(reconnect_initial_delay_seconds)
            or not isfinite(reconnect_max_delay_seconds)
            or reconnect_initial_delay_seconds <= 0
            or reconnect_max_delay_seconds < reconnect_initial_delay_seconds
        ):
            raise ValueError("Invalid reconnect backoff delays")
        if reconnect_max_attempts is not None and (
            type(reconnect_max_attempts) is not int or reconnect_max_attempts < 0
        ):
            raise ValueError("reconnect_max_attempts must be non-negative or None")
        validate_stream_options(stream_queue_size, stream_overflow)
        self._endpoints = {endpoint.connection: endpoint for endpoint in endpoints}
        self._transport_factory = transport_factory
        self._auth = auth if auth and auth.provider.on_credentials_expired else None
        self._versions: dict[ConnectionT, int] = {}
        self._expired: dict[ConnectionT, WebSocketConnectionLostError] = {}
        self._opened_at: dict[ConnectionT, float] = {}
        self._renewed: dict[ConnectionT, tuple[int, float]] = {}
        self._request_timeout_seconds = request_timeout_seconds
        self._stream_queue_size = stream_queue_size
        self._stream_overflow = stream_overflow
        self.reconnect = reconnect
        self._lazy = lazy
        self._reconnect_initial_delay_seconds = reconnect_initial_delay_seconds
        self._reconnect_max_delay_seconds = reconnect_max_delay_seconds
        self._max_attempts = reconnect_max_attempts
        self._should_retry = reconnect_should_retry
        self._random = reconnect_random or random.random
        self._on_state_change = on_state_change
        self._transports: dict[ConnectionT, ClientTransport] = {}
        self._connecting: dict[ConnectionT, asyncio.Task[ClientTransport]] = {}
        self._ever_connected: set[ConnectionT] = set()
        self._states = {
            name: WebSocketConnectionState.CONNECTING for name in self._endpoints
        }
        self._failures: dict[ConnectionT, BaseException | None] = {}
        self._closing = asyncio.Event()
        self._closed_future: asyncio.Future[BaseException | None] | None = None

    @property
    def request_timeout_seconds(self) -> float | None:
        return self._request_timeout_seconds

    def retry_delay_seconds(self, retry: int) -> float:
        fraction = self._random()
        if not isfinite(fraction) or not 0 <= fraction <= 1:
            raise ValueError("reconnect_random must return a value between 0 and 1")
        return fraction * min(
            self._reconnect_initial_delay_seconds * 2.0 ** min(retry - 1, 30),
            self._reconnect_max_delay_seconds,
        )

    @property
    def states(self) -> Mapping[ConnectionT, WebSocketConnectionState]:
        return MappingProxyType(dict(self._states))

    @property
    def state(self) -> WebSocketConnectionState:
        if self._closing.is_set() or self._failures:
            return WebSocketConnectionState.CLOSED
        if WebSocketConnectionState.RECONNECTING in self._states.values():
            return WebSocketConnectionState.RECONNECTING
        if WebSocketConnectionState.CONNECTED in self._states.values():
            return WebSocketConnectionState.CONNECTED
        return WebSocketConnectionState.CONNECTING

    @property
    def closed(self) -> asyncio.Future[BaseException | None]:
        if self._closed_future is None:
            self._closed_future = asyncio.get_running_loop().create_future()
        return self._closed_future

    def _transition(
        self,
        name: ConnectionT,
        state: WebSocketConnectionState,
        error: BaseException | None = None,
        *,
        first: bool = False,
    ) -> None:
        if self._closing.is_set() and state != WebSocketConnectionState.CLOSED:
            return
        if not first and self._states[name] == state:
            return
        self._states[name] = state
        if self._on_state_change is not None:
            try:
                self._on_state_change(name, state, error)
            except Exception:
                logging.getLogger(__name__).exception("WebSocket state callback failed")

    def _retryable(self, error: BaseException) -> bool:
        if not isinstance(error, Exception):
            return False
        if self._should_retry is not None:
            try:
                return bool(self._should_retry(error))
            except Exception:
                logging.getLogger(__name__).exception(
                    "WebSocket retry classifier failed"
                )
                return False
        if isinstance(error, WebSocketConnectError):
            return not error.permanent
        if isinstance(error, WebSocketConnectionLostError):
            if error.close_code == 1008:
                return error.reason == "credentials_expired"
            return error.close_code not in (1002, 1003, 1007, 1008, 1009)
        return False

    def _terminal(self, name: ConnectionT, error: BaseException | None) -> None:
        self._failures[name] = error
        if not self.closed.done():
            self.closed.set_result(error)
        self._transition(name, WebSocketConnectionState.CLOSED, error)

    def _transport_closed(
        self,
        name: ConnectionT,
        transport: ClientTransport,
        result: asyncio.Future[BaseException | None],
    ) -> None:
        if self._closing.is_set() or self._transports.get(name) is not transport:
            return
        self._transports.pop(name, None)
        error = result.result()
        if (
            self._auth
            and isinstance(error, WebSocketConnectionLostError)
            and error.close_code == 1008
            and error.reason == "credentials_expired"
        ):
            now = asyncio.get_running_loop().time()
            latest = self._renewed.get(name)
            # Stop renewing credentials that the peer rejects immediately.
            if (
                latest
                and latest[0] == self._auth.version
                and now - latest[1] < 60
                and now - self._opened_at[name] < self._reconnect_max_delay_seconds
            ) or (
                self.reconnect
                and (not self._retryable(error) or self._max_attempts == 0)
            ):
                self._terminal(name, error)
                return
            self._expired[name] = error
            self._transition(name, WebSocketConnectionState.RECONNECTING, error)
            if self.reconnect:
                self._start(name)
            return
        if (
            error is None
            or not self.reconnect
            or not self._retryable(error)
            or self._max_attempts == 0
        ):
            self._terminal(name, error)
            return
        self._transition(name, WebSocketConnectionState.RECONNECTING, error)
        self._start(name)

    def _start(self, name: ConnectionT) -> asyncio.Task[ClientTransport]:
        task = self._connecting.get(name)
        if task is None or task.done():
            task = asyncio.create_task(self._connect(name, self._endpoints[name].url))
            self._connecting[name] = task

            def done(result: asyncio.Task[ClientTransport]) -> None:
                if self._connecting.get(name) is result:
                    self._connecting.pop(name, None)
                if not result.cancelled():
                    error = result.exception()  # Proactive failures can have no waiter.
                    if (
                        error is not None
                        and name not in self._failures
                        and not self._closing.is_set()
                    ):
                        self._terminal(name, error)

            task.add_done_callback(done)
        return task

    async def get(self, connection: str | None) -> ClientTransport:
        if self._closing.is_set():
            raise WebSocketConnectionLostError(
                sent=False, reason="The WebSocket client is closed"
            )
        name = self._connection_name(connection)
        if self._lazy and name in self._failures:
            # Only a new call can start another attempt after a terminal failure.
            del self._failures[name]
            self._ever_connected.discard(name)
            self._closed_future = None
        if name in self._failures:
            raise self._failures[name] or WebSocketConnectionLostError(
                sent=False, reason="The WebSocket connection is closed"
            )
        transport = self._transports.get(name)
        if transport is not None:
            closed = getattr(transport, "closed", None)
            if isinstance(closed, asyncio.Future) and closed.done():
                self._transport_closed(name, transport, closed)
                if name in self._failures:
                    raise self._failures[name] or WebSocketConnectionLostError(
                        sent=False
                    )
            else:
                return transport
        try:
            return await asyncio.shield(self._start(name))
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if self._closing.is_set() and task is not None and not task.cancelling():
                raise WebSocketConnectionLostError(
                    sent=False, reason="The WebSocket client is closed"
                ) from None
            raise

    async def _connect(self, name: ConnectionT, url: str) -> ClientTransport:
        recovering = name in self._ever_connected
        if not recovering:
            self._transition(name, WebSocketConnectionState.CONNECTING, first=True)
        delay = self._reconnect_initial_delay_seconds
        attempts = 0
        while not self._closing.is_set():
            attempts += 1
            waiting = asyncio.timeout(self._request_timeout_seconds)
            try:
                async with waiting:
                    if self._auth and (expired := self._expired.pop(name, None)):
                        renewed = await with_renewal_errors(
                            self._auth.renew(
                                AuthContext("websocket", url), self._versions[name]
                            )
                        )
                        if not renewed:
                            if renewed is False:
                                expired.renewal = "declined"
                            self._terminal(name, expired)
                            raise expired
                        self._renewed[name] = (
                            self._auth.version,
                            asyncio.get_running_loop().time(),
                        )
                    transport, self._versions[name] = await self._transport_factory(
                        url,
                        subprotocols=self._endpoints[name].subprotocols,
                        request_timeout_seconds=self._request_timeout_seconds,
                        stream_queue_size=self._stream_queue_size,
                        stream_overflow=self._stream_overflow,
                    )
            except Exception as error:
                if name in self._failures:
                    raise
                if isinstance(error, TimeoutError) and waiting.expired():
                    mapped = WebSocketConnectError(
                        "WebSocket connection attempt timed out"
                    )
                    mapped.__cause__ = error
                    error = mapped
                if (
                    (isinstance(error, ApiError) and error.renewal is not None)
                    or not (recovering or self._lazy)
                    or not self.reconnect
                    or not self._retryable(error)
                    or (
                        self._max_attempts is not None
                        and attempts >= self._max_attempts
                    )
                ):
                    self._terminal(name, error)
                    raise error
                fraction = self._random()
                if not isfinite(fraction) or not 0 <= fraction <= 1:
                    error = ValueError(
                        "reconnect_random must return a value between 0 and 1"
                    )
                    self._terminal(name, error)
                    raise error
                self._transition(name, WebSocketConnectionState.RECONNECTING, error)
                await asyncio.sleep(fraction * delay)
                delay = min(self._reconnect_max_delay_seconds, delay * 2)
                continue
            if self._closing.is_set():
                await transport.aclose()
                raise WebSocketConnectionLostError(
                    sent=False, reason="The WebSocket client is closed"
                )
            self._transports[name] = transport
            self._ever_connected.add(name)
            self._opened_at[name] = asyncio.get_running_loop().time()
            self._transition(name, WebSocketConnectionState.CONNECTED)
            closed = getattr(transport, "closed", None)
            if isinstance(closed, asyncio.Future):
                closed.add_done_callback(
                    partial(self._transport_closed, name, transport)
                )
            return transport
        raise WebSocketConnectionLostError(
            sent=False, reason="The WebSocket client is closed"
        )

    async def open_all(self, connections: Iterable[ConnectionT] | None = None) -> None:
        waiters = [
            asyncio.create_task(self.get(connection))
            for connection in (self._endpoints if connections is None else connections)
        ]
        try:
            await asyncio.gather(*waiters)
        except BaseException:
            await self.aclose()
            raise
        finally:
            await asyncio.gather(*waiters, return_exceptions=True)

    async def aclose(self) -> None:
        if self._closing.is_set():
            return
        self._closing.set()
        if not self.closed.done():
            self.closed.set_result(None)
        for name in self._endpoints:
            if name not in self._ever_connected and name not in self._connecting:
                continue
            self._transition(name, WebSocketConnectionState.CLOSED)
        tasks = tuple(self._connecting.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._connecting.clear()
        transports = tuple(self._transports.values())
        self._transports.clear()
        await asyncio.gather(
            *(transport.aclose() for transport in transports), return_exceptions=True
        )

    def _connection_name(self, connection: str | None) -> ConnectionT:
        if connection is not None:
            for name in self._endpoints:
                if name == connection:
                    return name
            raise WebSocketTransportError(
                f"No endpoint is configured for connection {connection!r}"
            )
        if len(self._endpoints) == 1:
            return next(iter(self._endpoints))
        raise WebSocketTransportError(
            "The operation has no connection and cannot be dispatched across "
            "multiple transports"
        )


class ClientConnection[ClientT: _Closable, ConnectionT: str]:
    """The client of a ``connect`` call, entered, awaited, or opened.

    ``async with`` closes the client again; awaiting the connection or calling
    ``open()`` hands it to the caller, who closes it.
    """

    def __init__(
        self,
        *,
        client_factory: Callable[[WebSocketTransportPool[ConnectionT]], ClientT],
        pool: WebSocketTransportPool[ConnectionT],
        eager: bool = False,
        connections: Iterable[ConnectionT] | None = None,
    ) -> None:
        self._client_factory = client_factory
        self._pool = pool
        self._eager = eager
        self._connections = connections
        self._client: ClientT | None = None

    def lazy_client(self) -> ClientT:
        """Bind typed methods before the first call opens the connection."""
        if self._client is not None or self._eager:
            raise RuntimeError("Expected an unused lazy connection")
        self._client = self._client_factory(self._pool)
        return self._client

    async def open(self) -> ClientT:
        if self._client is not None:
            raise RuntimeError("A client connection cannot be opened more than once")
        if self._eager:
            await self._pool.open_all(self._connections)
        self._client = self._client_factory(self._pool)
        return self._client

    async def __aenter__(self) -> ClientT:
        return await self.open()

    def __await__(self) -> Generator[Any, None, ClientT]:
        return self.open().__await__()

    async def __aexit__(self, *args: object) -> None:
        if self._client is not None:
            await self._client.aclose()
