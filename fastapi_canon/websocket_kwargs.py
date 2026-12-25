from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from .error import AnyError
    from .routing import Requirements
    from .websockets import Limits, Middleware


class WebSocketTransportKwargs(TypedDict, total=False):
    version: int | None
    middleware: Sequence[Middleware]
    limits: Limits | None


class ConnectionKwargs(WebSocketTransportKwargs, total=False):
    raises: Sequence[AnyError]
    requires: Requirements


class WebSocketKwargs(ConnectionKwargs, total=False):
    name: str | None
    summary: str | None
    subprotocol: str | None
    session: bool


class MountKwargs(WebSocketTransportKwargs, total=False):
    name: str | None
    subprotocol: str | None
