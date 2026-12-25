from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from .error import AnyError
    from .routing import Requirements
    from .websockets import Limits, Middleware, SocketProtocol


class WebSocketTransportKwargs(TypedDict, total=False):
    version: int | None
    middleware: Sequence[Middleware]
    limits: Limits | None


class ConnectionKwargs(WebSocketTransportKwargs, total=False):
    raises: Sequence[AnyError]
    requires: Requirements


class _EndpointKwargs(ConnectionKwargs, total=False):
    name: str | None
    summary: str | None
    subprotocol: str | None


class WebSocketKwargs(_EndpointKwargs, total=False):
    session: bool


class SocketRouteKwargs(_EndpointKwargs, total=False):
    protocol: SocketProtocol | None


class StreamRouteKwargs(_EndpointKwargs, total=False):
    media_type: str | None
    input_media_type: str | None


class MountKwargs(WebSocketTransportKwargs, total=False):
    name: str | None
    subprotocol: str | None
