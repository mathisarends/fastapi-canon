from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from .error import ErrorDeclaration
    from .routing import Requirements
    from .websockets import Limits, Middleware


class WebSocketTransportKwargs(TypedDict, total=False):
    version: int | None
    middleware: Sequence[Middleware]
    limits: Limits | None


class ConnectionKwargs(WebSocketTransportKwargs, total=False):
    raises: Sequence[ErrorDeclaration]
    requires: Requirements


class MountKwargs(WebSocketTransportKwargs, total=False):
    name: str | None
    subprotocol: str | None
