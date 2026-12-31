import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Literal, Required, Self, TypedDict

from automation_client.transport.auth import AuthContext, AuthSession

from .endpoints import ConnectionName, Endpoint, resolve_endpoints
from .internal import (
    ClientConnection,
    ClientTransport,
    WebSocketClientCore,
    WebSocketClientMiddleware,
    WebSocketConnectError,
    WebSocketConnectionState,
    WebSocketStreamOverflowHandler,
    WebSocketTransportPool,
    WebSocketTransportSource,
)
from .internal.connection import with_renewal_errors
from .namespaces import Browser, Tasks
from .sockets import (
    SocketConnectionFactory,
    SocketConnectionStream,
    SocketEndpoint,
    SocketOpener,
    SocketTransport,
)
from .streams import (
    BinaryStreamEndpoint,
    BinaryStreamOpener,
    BinaryStreamTransport,
    BinaryWebSocketFactory,
    BinaryWebSocketStream,
)
from .transport import WebSocketFactory, WebSocketTransport

type WebSocketStateHandler = Callable[
    [ConnectionName, WebSocketConnectionState, BaseException | None], None
]


class WebSocketAdapter(TypedDict, total=False):
    """Reuse a client transport or a map of transports keyed by connection."""

    transports: Required[ClientTransport | Mapping[ConnectionName, ClientTransport]]
    close_transport: bool
    middleware: Iterable[WebSocketClientMiddleware]
    stream_queue_size: int
    stream_overflow: Literal["error", "drop_oldest"]
    on_stream_overflow: WebSocketStreamOverflowHandler | None
    retry_attempts: int
    retry_attempt_timeout_seconds: float | None
    stream_opener: BinaryStreamOpener | None
    socket_opener: SocketOpener | None
    variables: Mapping[str, object] | None


class WebSocketOptions(TypedDict, total=False):
    """WebSocket settings shared by the client and its dedicated sessions."""

    base_url: str | None
    connections: Mapping[ConnectionName, str | Endpoint] | None
    request_timeout_seconds: float | None
    stream_queue_size: int
    stream_overflow: Literal["error", "drop_oldest"]
    on_stream_overflow: WebSocketStreamOverflowHandler | None
    retry_attempts: int
    retry_attempt_timeout_seconds: float | None
    socket_factory: WebSocketFactory | None
    stream_socket_factory: BinaryWebSocketFactory | None
    socket_connection_factory: SocketConnectionFactory | None
    middleware: Iterable[WebSocketClientMiddleware]
    reconnect: bool
    reconnect_initial_delay_seconds: float
    reconnect_max_delay_seconds: float
    reconnect_max_attempts: int | None
    reconnect_should_retry: Callable[[Exception], bool] | None
    reconnect_random: Callable[[], float] | None
    on_state_change: WebSocketStateHandler | None


def socket_variables(options: WebSocketOptions) -> dict[str, object]:
    connected: dict[str, object] = {}
    if (value := options.get("base_url")) is not None:
        connected["baseUrl"] = value
    return connected


class WebSocketClient:
    def __init__(
        self,
        transport: (
            ClientTransport
            | Mapping[ConnectionName, ClientTransport]
            | WebSocketTransportSource
        ),
        *,
        close_transport: bool = False,
        middleware: Iterable[WebSocketClientMiddleware] = (),
        stream_queue_size: int = 100,
        stream_overflow: Literal["error", "drop_oldest"] = "error",
        on_stream_overflow: WebSocketStreamOverflowHandler | None = None,
        retry_attempts: int = 0,
        retry_attempt_timeout_seconds: float | None = None,
        stream_opener: BinaryStreamOpener | None = None,
        socket_opener: SocketOpener | None = None,
        variables: Mapping[str, object] | None = None,
    ) -> None:
        self._close_task: asyncio.Task[None] | None = None
        self._core = WebSocketClientCore(
            transport,
            close_transport=close_transport,
            middleware=middleware,
            supports_metadata=True,
            stream_queue_size=stream_queue_size,
            stream_overflow=stream_overflow,
            on_stream_overflow=on_stream_overflow,
            retry_attempts=retry_attempts,
            retry_attempt_timeout_seconds=retry_attempt_timeout_seconds,
            stream_opener=stream_opener,
            socket_opener=socket_opener,
            variables=variables,
        )
        self.browser = Browser(self._core)
        self.tasks = Tasks(self._core)

    @property
    def closed(self) -> asyncio.Future[BaseException | None]:
        return self._core.closed

    @property
    def state(self) -> WebSocketConnectionState:
        return self._core.state

    @property
    def states(self) -> Mapping[str, WebSocketConnectionState]:
        return self._core.states

    @property
    def dropped_stream_messages(self) -> int:
        return self._core.dropped_stream_messages

    @classmethod
    def with_transports(
        cls,
        transports: ClientTransport | Mapping[ConnectionName, ClientTransport],
        *,
        close_transport: bool = False,
        middleware: Iterable[WebSocketClientMiddleware] = (),
        stream_queue_size: int = 100,
        stream_overflow: Literal["error", "drop_oldest"] = "error",
        on_stream_overflow: WebSocketStreamOverflowHandler | None = None,
        retry_attempts: int = 0,
        retry_attempt_timeout_seconds: float | None = None,
        stream_opener: BinaryStreamOpener | None = None,
        socket_opener: SocketOpener | None = None,
        variables: Mapping[str, object] | None = None,
    ) -> Self:
        """Build a client on transports the caller owns, for tests and adapters."""
        return cls(
            transports,
            close_transport=close_transport,
            middleware=middleware,
            stream_queue_size=stream_queue_size,
            stream_overflow=stream_overflow,
            on_stream_overflow=on_stream_overflow,
            retry_attempts=retry_attempts,
            retry_attempt_timeout_seconds=retry_attempt_timeout_seconds,
            stream_opener=stream_opener,
            socket_opener=socket_opener,
            variables=variables,
        )

    @classmethod
    def connect(
        cls,
        *,
        base_url: str | None = None,
        connections: Mapping[ConnectionName, str | Endpoint] | None = None,
        request_timeout_seconds: float | None = 30.0,
        stream_queue_size: int = 100,
        stream_overflow: Literal["error", "drop_oldest"] = "error",
        on_stream_overflow: WebSocketStreamOverflowHandler | None = None,
        retry_attempts: int = 0,
        retry_attempt_timeout_seconds: float | None = None,
        auth: AuthSession | None = None,
        socket_factory: WebSocketFactory | None = None,
        stream_socket_factory: BinaryWebSocketFactory | None = None,
        socket_connection_factory: SocketConnectionFactory | None = None,
        middleware: Iterable[WebSocketClientMiddleware] = (),
        lazy: bool = False,
        open_connections: Iterable[ConnectionName] | None = None,
        path_variables: Mapping[str, object] | None = None,
        reconnect: bool = False,
        reconnect_initial_delay_seconds: float = 0.25,
        reconnect_max_delay_seconds: float = 5.0,
        reconnect_max_attempts: int | None = None,
        reconnect_should_retry: Callable[[Exception], bool] | None = None,
        reconnect_random: Callable[[], float] | None = None,
        on_state_change: WebSocketStateHandler | None = None,
    ) -> ClientConnection[Self, ConnectionName]:
        """Open every declared connection unless ``lazy=True`` is set."""

        variables: dict[str, object] = {
            "baseUrl": base_url,
        }

        async def handshake[T](
            url: str, connect: Callable[[Mapping[str, str] | None], Awaitable[T]]
        ) -> tuple[T, int]:
            if auth is None:
                return await connect(None), 0
            context = AuthContext("websocket", url)
            headers, version, _ = await with_renewal_errors(auth.credentials(context))
            try:
                return await connect(headers), version
            except WebSocketConnectError as error:
                if error.status != 401:
                    raise
                renewed = await with_renewal_errors(auth.renew(context, version))
                if not renewed:
                    if renewed is False:
                        error.renewal = "declined"
                    raise
            headers, version, _ = await with_renewal_errors(auth.credentials(context))
            return await connect(headers), version

        async def open_transport(
            endpoint_url: str,
            *,
            subprotocols: tuple[str, ...],
            request_timeout_seconds: float | None,
            stream_queue_size: int,
            stream_overflow: str,
        ) -> tuple[ClientTransport, int]:
            return await handshake(
                endpoint_url,
                lambda headers: WebSocketTransport.open(
                    endpoint_url,
                    subprotocols=subprotocols,
                    request_timeout_seconds=request_timeout_seconds,
                    stream_queue_size=stream_queue_size,
                    stream_overflow=stream_overflow,
                    headers=headers,
                    socket_factory=socket_factory,
                    on_stream_overflow=on_stream_overflow,
                ),
            )

        async def open_stream(endpoint: BinaryStreamEndpoint) -> BinaryStreamTransport:
            opened, _ = await handshake(
                endpoint.url,
                lambda headers: BinaryWebSocketStream.open(
                    endpoint,
                    headers=headers,
                    socket_factory=stream_socket_factory,
                ),
            )
            return opened

        async def open_socket_transport(endpoint: SocketEndpoint) -> SocketTransport:
            opened, _ = await handshake(
                endpoint.url,
                lambda headers: SocketConnectionStream.open(
                    endpoint,
                    headers=headers,
                    socket_factory=socket_connection_factory,
                ),
            )
            return opened

        pool = WebSocketTransportPool(
            endpoints=resolve_endpoints(
                {**variables, **(path_variables or {})}, connections
            ),
            auth=auth,
            transport_factory=open_transport,
            request_timeout_seconds=request_timeout_seconds,
            stream_queue_size=stream_queue_size,
            stream_overflow=stream_overflow,
            reconnect=reconnect,
            lazy=lazy,
            reconnect_initial_delay_seconds=reconnect_initial_delay_seconds,
            reconnect_max_delay_seconds=reconnect_max_delay_seconds,
            reconnect_max_attempts=reconnect_max_attempts,
            reconnect_should_retry=reconnect_should_retry,
            reconnect_random=reconnect_random,
            on_state_change=on_state_change,
        )
        return ClientConnection(
            client_factory=lambda transports: cls(
                transports,
                close_transport=True,
                middleware=middleware,
                on_stream_overflow=on_stream_overflow,
                retry_attempts=retry_attempts,
                retry_attempt_timeout_seconds=retry_attempt_timeout_seconds,
                stream_queue_size=stream_queue_size,
                stream_overflow=stream_overflow,
                stream_opener=open_stream,
                socket_opener=open_socket_transport,
                variables={
                    name: value
                    for name, value in variables.items()
                    if value is not None
                },
            ),
            pool=pool,
            eager=not lazy,
            connections=open_connections,
        )

    async def aclose(self) -> None:
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._core.aclose())
        await asyncio.shield(self._close_task)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()
