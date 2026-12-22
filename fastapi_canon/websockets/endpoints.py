from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import unquote

from pydantic import BaseModel

from fastapi_canon.error import AnyError

from .connection import Limits
from .drain import RpcDrain
from .middleware import RpcMiddlewareLike
from .namespace import WebSocketNamespace
from .protocol import RpcProtocol, RpcSocketDefinition, RpcStreamDefinition

ENDPOINT_ATTRIBUTE = "__canon_rpc_endpoint__"
DEFAULT_ENDPOINT_NAME_ATTRIBUTE = "__canon_rpc_default_endpoint_name__"
SOURCE_NAMESPACE_ATTRIBUTE = "__canon_source_namespaces__"


class RpcService(Protocol):
    @property
    def version(self) -> int:
        """Protocol version the service publishes."""

    @property
    def protocol(self) -> RpcProtocol:
        """Frozen protocol of every mounted endpoint."""

    @property
    def drain(self) -> RpcDrain:
        """Drain that tracks the service's connections."""

    def freeze(self) -> RpcProtocol:
        """Materialize and return the service protocol."""


@dataclass(frozen=True, slots=True, eq=False)
class RpcEndpoint[ContextT]:
    service: RpcService
    name: str
    path: str
    namespaces: tuple[WebSocketNamespace, ...]
    limits: Limits
    subprotocol: str | None
    summary: str | None
    path_variables: tuple[str, ...]
    path_model: type[BaseModel] | None = None
    context: type[ContextT] | None = None
    middleware: tuple[RpcMiddlewareLike, ...] = ()
    _protocol: RpcProtocol | None = field(default=None, init=False, repr=False)

    @property
    def protocol(self) -> RpcProtocol:
        if self._protocol is not None:
            return self._protocol
        self.service.freeze()
        service_protocol = self.service.protocol
        methods = tuple(
            method for method in service_protocol.methods if method.server == self.name
        )
        subscriptions = tuple(
            subscription
            for subscription in service_protocol.subscriptions
            if subscription.server == self.name
        )
        protocol = RpcProtocol(
            methods=methods,
            subscriptions=subscriptions,
            version=self.service.version,
        )
        object.__setattr__(self, "_protocol", protocol)
        return protocol

    def match(self, path: str) -> dict[str, str] | None:
        return match_path(self.path, path)


@dataclass(frozen=True, slots=True, eq=False)
class RpcStreamEndpoint[ContextT]:
    service: RpcService
    name: str
    path: str
    stream: RpcStreamDefinition
    limits: Limits
    subprotocol: str | None
    summary: str | None
    path_variables: tuple[str, ...]
    context: type[ContextT] | None = None
    raises: tuple[AnyError, ...] = ()
    middleware: tuple[RpcMiddlewareLike, ...] = ()

    def match(self, path: str) -> dict[str, str] | None:
        return match_path(self.path, path)


@dataclass(frozen=True, slots=True, eq=False)
class RpcSocketEndpoint[ContextT]:
    service: RpcService
    name: str
    path: str
    socket: RpcSocketDefinition
    limits: Limits
    subprotocol: str | None
    summary: str | None
    path_variables: tuple[str, ...]
    context: type[ContextT] | None = None
    raises: tuple[AnyError, ...] = ()
    middleware: tuple[RpcMiddlewareLike, ...] = ()

    def match(self, path: str) -> dict[str, str] | None:
        return match_path(self.path, path)


type RpcAnyEndpoint = RpcEndpoint[Any] | RpcStreamEndpoint[Any] | RpcSocketEndpoint[Any]


def match_path(template: str, path: str) -> dict[str, str] | None:
    names = re.findall(r"{([^{}]+)}", template)
    pattern = (
        "^"
        + re.sub(
            r"{[^{}]+}",
            r"([^/]+)",
            re.escape(template).replace(r"\{", "{").replace(r"\}", "}"),
        )
        + "$"
    )
    match = re.match(pattern, path)
    return (
        None
        if match is None
        else {
            name: unquote(value)
            for name, value in zip(names, match.groups(), strict=True)
        }
    )
