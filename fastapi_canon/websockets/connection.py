import asyncio
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from math import isfinite
from time import time
from types import MappingProxyType
from typing import Any, Protocol, Self

from fastapi_canon.errors import CanonError, ConfigurationError


class RpcStateError(CanonError, RuntimeError):
    pass


class RpcRejection(StrEnum):
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    PROTOCOL_ERROR = "protocol_error"
    UNAVAILABLE = "unavailable"
    INTERNAL_ERROR = "internal_error"


class RpcConnectionClose(StrEnum):
    NORMAL = "normal"
    SHUTDOWN = "shutdown"
    SERVICE_RESTART = "service_restart"
    PROTOCOL_ERROR = "protocol_error"
    POLICY_VIOLATION = "policy_violation"
    MESSAGE_TOO_BIG = "message_too_big"
    INTERNAL_ERROR = "internal_error"
    TRY_AGAIN_LATER = "try_again_later"
    OTHER = "other"


CLOSE_BY_CODE = MappingProxyType(
    {
        1000: RpcConnectionClose.NORMAL,
        1001: RpcConnectionClose.SHUTDOWN,
        1012: RpcConnectionClose.SERVICE_RESTART,
        1002: RpcConnectionClose.PROTOCOL_ERROR,
        1008: RpcConnectionClose.POLICY_VIOLATION,
        1009: RpcConnectionClose.MESSAGE_TOO_BIG,
        1011: RpcConnectionClose.INTERNAL_ERROR,
        1013: RpcConnectionClose.TRY_AGAIN_LATER,
    }
)


class Disconnect(Exception):
    def __init__(
        self,
        close: RpcConnectionClose | int = RpcConnectionClose.NORMAL,
        reason: str = "",
    ) -> None:
        if isinstance(close, RpcConnectionClose):
            self.code = close
            self.raw_close_code = None
        else:
            self.code = CLOSE_BY_CODE.get(close, RpcConnectionClose.OTHER)
            self.raw_close_code = close
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True, slots=True)
class Handshake:
    path: str
    headers: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    query_params: Mapping[str, str] = field(
        default_factory=lambda: MappingProxyType({})
    )
    path_params: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    subprotocols: tuple[str, ...] = ()
    client: tuple[str, int] | None = None


@dataclass(frozen=True, slots=True)
class ConnectionExpiry:
    expires_at: float

    def __post_init__(self) -> None:
        _validate_expiry(self.expires_at)


class RpcReject(Exception):
    def __init__(
        self,
        rejection: RpcRejection,
        reason: str = "",
        *,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.rejection = rejection
        self.reason = reason
        self.headers = headers
        super().__init__(reason)


type RpcRejectionMapper = Callable[[Exception], RpcReject | None]
type RpcRejections = Mapping[type[Exception], RpcRejection] | RpcRejectionMapper

REJECTION_CLOSES = MappingProxyType(
    {
        RpcRejection.UNAUTHORIZED: RpcConnectionClose.POLICY_VIOLATION,
        RpcRejection.FORBIDDEN: RpcConnectionClose.POLICY_VIOLATION,
        RpcRejection.NOT_FOUND: RpcConnectionClose.POLICY_VIOLATION,
        RpcRejection.PROTOCOL_ERROR: RpcConnectionClose.PROTOCOL_ERROR,
        RpcRejection.UNAVAILABLE: RpcConnectionClose.TRY_AGAIN_LATER,
        RpcRejection.INTERNAL_ERROR: RpcConnectionClose.INTERNAL_ERROR,
    }
)


def rejection_for(
    error: Exception, rejections: RpcRejections | None
) -> RpcReject | None:
    if isinstance(error, RpcReject):
        return error
    if rejections is None:
        return None
    if isinstance(rejections, Mapping):
        return next(
            (
                RpcReject(rejection, str(error))
                for exception, rejection in rejections.items()
                if isinstance(error, exception)
            ),
            None,
        )
    return rejections(error)


def chain_rejections(*levels: RpcRejections | None) -> RpcRejections | None:
    present = [level for level in levels if level is not None]
    if len(present) <= 1:
        return present[0] if present else None

    def reject(error: Exception) -> RpcReject | None:
        for level in present:
            rejected = rejection_for(error, level)
            if rejected is not None:
                return rejected
        return None

    return reject


class RpcWebSocket(Protocol):
    @property
    def handshake(self) -> Handshake:
        """Request details of the opening handshake."""

    async def accept(self, subprotocol: str | None = None) -> None:
        """Accept the connection, optionally selecting a subprotocol."""

    async def reject(
        self,
        rejection: RpcRejection,
        reason: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        """Reject the handshake with an HTTP denial or a close."""

    async def receive(self) -> str | bytes:
        """Return the next text or binary message."""

    async def send(self, message: str) -> None:
        """Send a text message."""

    async def send_bytes(self, data: bytes) -> None:
        """Send a binary message."""

    async def close(self, close: RpcConnectionClose, reason: str) -> None:
        """Close the connection with this code and reason."""


@dataclass(frozen=True, slots=True)
class Limits:
    max_concurrency: int = 32
    max_queue_size: int = 128
    max_message_bytes: int | None = 1_048_576
    send_timeout_seconds: float | None = 10.0
    max_batch_size: int = 32
    max_streams: int = 100
    max_pending_requests: int = 1024
    request_timeout_seconds: float | None = None

    def __post_init__(self) -> None:
        _check_timeouts(self)
        _check_sizes(self)


def _check_timeouts(limits: Limits) -> None:
    timeout = limits.request_timeout_seconds
    if timeout is not None and (
        not isinstance(timeout, (int, float))
        or isinstance(timeout, bool)
        or not isfinite(timeout)
        or timeout <= 0
    ):
        raise ConfigurationError(
            "request_timeout_seconds must be finite and positive or None"
        )
    if limits.send_timeout_seconds is not None and limits.send_timeout_seconds <= 0:
        raise ConfigurationError("send_timeout_seconds must be positive or None")


def _check_sizes(limits: Limits) -> None:
    if limits.max_concurrency < 1 or limits.max_queue_size < 1:
        raise ConfigurationError("RPC limits must be at least 1")
    if limits.max_message_bytes is not None and limits.max_message_bytes < 1:
        raise ConfigurationError("max_message_bytes must be at least 1 or None")
    if limits.max_batch_size < 0:
        raise ConfigurationError("max_batch_size must be at least 0")
    if limits.max_streams < 1:
        raise ConfigurationError("max_streams must be at least 1")
    if limits.max_pending_requests < 1:
        raise ConfigurationError("max_pending_requests must be at least 1")


class Connection:
    __slots__ = (
        "_accepted",
        "_close_code",
        "_close_reason",
        "_closed",
        "_endpoint",
        "_expires_at",
        "_expiry_timer",
        "_handshake",
        "_on_close",
        "_path_params",
        "_raw_close_code",
        "_startup_task",
    )

    _endpoint: str
    _handshake: Handshake
    _path_params: Mapping[str, str]
    _accepted: bool
    _closed: bool
    _close_code: RpcConnectionClose | None
    _close_reason: str
    _raw_close_code: int | None
    _on_close: Callable[[RpcConnectionClose, str, int | None], None] | None
    _expires_at: float | None
    _expiry_timer: asyncio.TimerHandle | None
    _startup_task: asyncio.Task[object] | None

    def __init__(self) -> None:
        raise TypeError("Connection instances are created by Canon")

    @classmethod
    def create(
        cls,
        endpoint: str,
        socket: RpcWebSocket,
        path_params: Mapping[str, str] | None = None,
    ) -> Self:
        self = cls.__new__(cls)
        self._endpoint = endpoint
        self._handshake = socket.handshake
        self._path_params = MappingProxyType(
            dict(
                path_params if path_params is not None else socket.handshake.path_params
            )
        )
        self._accepted = False
        self._closed = False
        self._close_code = None
        self._close_reason = ""
        self._raw_close_code = None
        self._on_close = None
        self._expires_at = None
        self._expiry_timer = None
        self._startup_task = None
        return self

    @property
    def endpoint(self) -> str:
        return self._endpoint

    @property
    def path(self) -> str:
        return self._handshake.path

    @property
    def path_params(self) -> Mapping[str, str]:
        return self._path_params

    @property
    def query_params(self) -> Mapping[str, str]:
        return MappingProxyType(dict(self._handshake.query_params))

    @property
    def headers(self) -> Mapping[str, str]:
        return _Headers(self._handshake.headers)

    @property
    def subprotocols(self) -> tuple[str, ...]:
        return self._handshake.subprotocols

    @property
    def client(self) -> tuple[str, int] | None:
        return self._handshake.client

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def close_code(self) -> RpcConnectionClose | None:
        return self._close_code

    @property
    def close_reason(self) -> str:
        return self._close_reason

    @property
    def raw_close_code(self) -> int | None:
        return self._raw_close_code

    @property
    def expires_at(self) -> float | None:
        return self._expires_at

    @expires_at.setter
    def expires_at(self, value: float | None) -> None:
        if value is not None:
            _validate_expiry(value)
        self._expires_at = value
        self._arm_expiry()

    def expire_at(self, timestamp: float | None) -> None:
        self.expires_at = timestamp

    def record_close(
        self,
        code: RpcConnectionClose,
        reason: str = "",
        raw_close_code: int | None = None,
    ) -> None:
        self._close_code = code
        self._close_reason = reason
        self._raw_close_code = raw_close_code

    def mark_accepted(self) -> None:
        self._accepted = True
        self._arm_expiry()

    def track_startup(self, task: asyncio.Task[object] | None) -> None:
        self._startup_task = task

    def set_close_handler(
        self, callback: Callable[[RpcConnectionClose, str, int | None], None]
    ) -> None:
        self._on_close = callback
        if self._close_reason == "credentials_expired":
            callback(RpcConnectionClose.POLICY_VIOLATION, "credentials_expired", None)

    def mark_closed(self) -> None:
        self._closed = True
        self._startup_task = None
        if self._expiry_timer is not None:
            self._expiry_timer.cancel()
            self._expiry_timer = None

    async def close(
        self, close: RpcConnectionClose = RpcConnectionClose.NORMAL, *, reason: str = ""
    ) -> None:
        if not self._accepted:
            raise RpcStateError(
                "Connection.close() is only valid after the connection was accepted"
            )
        if self._on_close is not None:
            self._on_close(close, reason, None)

    def _arm_expiry(self) -> None:
        if self._expiry_timer is not None:
            self._expiry_timer.cancel()
            self._expiry_timer = None
        if self._accepted and not self._closed and self._expires_at is not None:
            self._expiry_timer = _schedule_expiry(self._expires_at, self._expire)

    def _expire(self) -> None:
        self._expiry_timer = None
        if self._closed or self._close_code is not None:
            return
        if self._on_close is not None:
            self._on_close(
                RpcConnectionClose.POLICY_VIOLATION, "credentials_expired", None
            )
        else:
            self._close_code = RpcConnectionClose.POLICY_VIOLATION
            self._close_reason = "credentials_expired"
        if self._startup_task is not None:
            self._startup_task.cancel(STARTUP_EXPIRED)
            self._startup_task = None


def _validate_expiry(value: float) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
    ):
        raise ConfigurationError("Connection expiry must be a finite Unix timestamp")


def _schedule_expiry(
    expires_at: float, callback: Callable[[], None]
) -> asyncio.TimerHandle:
    loop = asyncio.get_running_loop()
    return loop.call_at(loop.time() + max(0.0, expires_at - time()), callback)


type RpcBeforeAccept = Callable[
    [Handshake], Awaitable[Mapping[type[Any], object] | None]
]


class _Headers(Mapping[str, str]):
    def __init__(self, values: Mapping[str, str]) -> None:
        self._values = {key.lower(): value for key, value in values.items()}

    def __getitem__(self, key: str) -> str:
        return self._values[key.lower()]

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)


STARTUP_EXPIRED = object()
