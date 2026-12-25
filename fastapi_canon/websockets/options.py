from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypedDict

from .drain import Drain
from .errors import ProtocolDefinitionError

if TYPE_CHECKING:
    from pydantic import BaseModel

    from fastapi_canon.error import AnyError
    from fastapi_canon.routing import (
        Requirements,
    )

    from .connection import Limits
    from .dependencies import DependencyResolver
    from .middleware import Middleware
    from .sockets import SocketProtocol


@dataclass(frozen=True, slots=True)
class ServeOptions:
    resolver: DependencyResolver | None = None
    context: Mapping[type[Any], object] | None = None
    drain: Drain = field(default_factory=Drain)


class DefinitionOptions(TypedDict, total=False):
    version: int | None
    middleware: Sequence[Middleware]
    limits: Limits | None


class StreamOptions(TypedDict, total=False):
    summary: str | None
    raises: Sequence[AnyError]
    requires: Requirements


class MethodOptions(StreamOptions, total=False):
    timeout_seconds: float | None
    idempotent: bool


class EndpointOptions(TypedDict, total=False):
    name: str | None
    middleware: Sequence[Middleware]
    limits: Limits | None
    subprotocol: str | None
    summary: str | None
    raises: Sequence[AnyError]


class SocketOptions(EndpointOptions, total=False):
    path_model: type[BaseModel] | None


class SocketDeclaration(TypedDict, total=False):
    name: str | None
    protocol: SocketProtocol | None
    summary: str | None


class MountOptions(DefinitionOptions, total=False):
    name: str | None
    subprotocol: str | None


class SocketDeclarationOptions(DefinitionOptions, total=False):
    raises: Sequence[AnyError]
    requires: Requirements


def checked_version(version: object) -> int | None:
    if version is None:
        return None
    if not isinstance(version, int) or version < 1:
        raise ProtocolDefinitionError(
            "WebSocket contract version must be a positive integer"
        )
    return version


def check_option_names(options: Mapping[str, object], known: Iterable[str]) -> None:
    accepted = set(known)
    unknown = options.keys() - accepted
    if unknown:
        raise ProtocolDefinitionError(
            f"Unexpected WebSocket option {min(unknown)!r}, "
            f"expected one of {', '.join(sorted(accepted))}"
        )
