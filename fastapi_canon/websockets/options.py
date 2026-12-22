from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TypedDict

from .drain import RpcDrain

if TYPE_CHECKING:
    from fastapi.params import Depends
    from pydantic import BaseModel

    from fastapi_canon.error import AnyError
    from fastapi_canon.routing import (
        Requirements,
    )

    from .connection import Limits
    from .dependencies import RpcResolver
    from .middleware import RpcMiddlewareLike
    from .sockets import MessageType, SocketProtocol

type NamespaceConnection = Literal["shared", "dedicated"]


@dataclass(frozen=True, slots=True)
class ServeOptions:
    resolver: RpcResolver | None = None
    context: Mapping[type[Any], object] | None = None
    drain: RpcDrain = field(default_factory=RpcDrain)


class DefinitionOptions(TypedDict, total=False):
    version: int
    middleware: Sequence[RpcMiddlewareLike]
    limits: Limits | None


class EndpointOptions(TypedDict, total=False):
    name: str | None
    middleware: Sequence[RpcMiddlewareLike]
    limits: Limits | None
    subprotocol: str | None
    summary: str | None
    raises: Sequence[AnyError]


class RpcSocketOptions(EndpointOptions, total=False):
    path_model: type[BaseModel] | None


class SocketDeclaration(TypedDict, total=False):
    name: str | None
    protocol: SocketProtocol | None
    messages: Iterable[MessageType] | None
    summary: str | None


class ConnectionOptions(DefinitionOptions, total=False):
    context: Callable[..., Awaitable[Any]] | None


class MountOptions(ConnectionOptions, total=False):
    name: str | None
    subprotocol: str | None


class SocketDeclarationOptions(ConnectionOptions, total=False):
    raises: Sequence[AnyError]
    connection: NamespaceConnection
    dependencies: Sequence[Depends]
    requires: Requirements


def check_option_names(options: Mapping[str, object], known: Iterable[str]) -> None:
    unknown = options.keys() - set(known)
    if unknown:
        raise TypeError(f"Unexpected RPC option {min(unknown)!r}")
