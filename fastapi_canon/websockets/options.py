from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, TypedDict

if TYPE_CHECKING:
    from fastapi.params import Depends
    from pydantic import BaseModel

    from fastapi_canon.routing import (
        Requirements,
    )

    from .connection import Limits, RpcBeforeAccept, RpcRejections
    from .dependencies import RpcResolverLike, RpcResolverScope
    from .drain import RpcDrain
    from .errors import (
        RpcErrorDeclaration,
        RpcErrorMapper,
        RpcRejectionDeclaration,
    )
    from .middleware import RpcMiddlewareLike
    from .sockets import MessageType, SocketProtocol

type NamespaceConnection = Literal["shared", "dedicated"]


@dataclass(frozen=True, slots=True)
class ServeOptions:
    resolver: RpcResolverLike | None = None
    context: object | Mapping[type[Any], object] | None = None
    error_mapper: RpcErrorMapper | None = None
    limits: Limits | None = None
    before_accept: RpcBeforeAccept | None = None
    rejections: RpcRejections | None = None
    middleware: Sequence[RpcMiddlewareLike] = ()


class ServerOptions(TypedDict, total=False):
    context: object | Mapping[type[Any], object] | None
    resolver: RpcResolverLike | None
    error_mapper: RpcErrorMapper | None
    limits: Limits | None
    middleware: Sequence[RpcMiddlewareLike]


class DefinitionOptions(TypedDict, total=False):
    version: int
    error_mapper: RpcErrorMapper | None
    middleware: Sequence[RpcMiddlewareLike]
    limits: Limits | None
    drain: RpcDrain | None
    rejects: Sequence[RpcRejectionDeclaration]


class EndpointOptions(TypedDict, total=False):
    name: str | None
    middleware: Sequence[RpcMiddlewareLike]
    limits: Limits | None
    subprotocol: str | None
    summary: str | None
    before_accept: RpcBeforeAccept | None
    rejects: Sequence[RpcRejectionDeclaration]


class StreamOptions(EndpointOptions, total=False):
    error_mapper: RpcErrorMapper | None


class RpcSocketOptions(StreamOptions, total=False):
    path_model: type[BaseModel] | None


class SocketDeclaration(TypedDict, total=False):
    name: str | None
    protocol: SocketProtocol | None
    messages: Iterable[MessageType] | None
    closes: Iterable[RpcRejectionDeclaration]
    summary: str | None


class SocketDeclarationOptions(TypedDict, total=False):
    raises: Iterable[RpcErrorDeclaration]
    resolver_scope: RpcResolverScope
    connection: NamespaceConnection
    version: int
    context: Callable[..., Awaitable[Any]] | None
    rejects: Sequence[RpcRejectionDeclaration]
    rejections: RpcRejections | None
    middleware: Sequence[RpcMiddlewareLike]
    limits: Limits | None
    drain: RpcDrain | None
    dependencies: Sequence[Depends]
    requires: Requirements


def check_option_names(options: Mapping[str, object], known: Iterable[str]) -> None:
    unknown = options.keys() - set(known)
    if unknown:
        raise TypeError(f"Unexpected RPC option {min(unknown)!r}")
