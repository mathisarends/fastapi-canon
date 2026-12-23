from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import unquote

from pydantic import BaseModel

from fastapi_canon.error import AnyError

from .connection import Limits
from .middleware import Middleware
from .namespace import WebSocketNamespace
from .protocol import ServiceProtocol, SocketDefinition, StreamDefinition

ENDPOINT_ATTRIBUTE = "__canon_endpoint__"
DEFAULT_ENDPOINT_NAME_ATTRIBUTE = "__canon_default_endpoint_name__"
SOURCE_NAMESPACE_ATTRIBUTE = "__canon_source_namespaces__"


class EndpointService(Protocol):
    @property
    def version(self) -> int:
        """Protocol version the service publishes."""

    @property
    def protocol(self) -> ServiceProtocol:
        """Frozen protocol of every mounted endpoint."""

    def freeze(self) -> ServiceProtocol:
        """Materialize and return the service protocol."""


@dataclass(frozen=True, slots=True, eq=False)
class MethodEndpoint:
    service: EndpointService
    name: str
    path: str
    namespaces: tuple[WebSocketNamespace, ...]
    limits: Limits
    subprotocol: str | None
    summary: str | None
    path_variables: tuple[str, ...]
    path_model: type[BaseModel] | None = None
    middleware: tuple[Middleware, ...] = ()
    _protocol: ServiceProtocol | None = field(default=None, init=False, repr=False)

    @property
    def protocol(self) -> ServiceProtocol:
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
        protocol = ServiceProtocol(
            methods=methods,
            subscriptions=subscriptions,
            version=self.service.version,
        )
        object.__setattr__(self, "_protocol", protocol)
        return protocol

    def match(self, path: str) -> dict[str, str] | None:
        return match_path(self.path, path)


@dataclass(frozen=True, slots=True, eq=False)
class StreamEndpoint:
    service: EndpointService
    name: str
    path: str
    stream: StreamDefinition
    limits: Limits
    subprotocol: str | None
    summary: str | None
    path_variables: tuple[str, ...]
    raises: tuple[AnyError, ...] = ()
    middleware: tuple[Middleware, ...] = ()

    def match(self, path: str) -> dict[str, str] | None:
        return match_path(self.path, path)


@dataclass(frozen=True, slots=True, eq=False)
class SocketEndpoint:
    service: EndpointService
    name: str
    path: str
    socket: SocketDefinition
    limits: Limits
    subprotocol: str | None
    summary: str | None
    path_variables: tuple[str, ...]
    raises: tuple[AnyError, ...] = ()
    middleware: tuple[Middleware, ...] = ()

    def match(self, path: str) -> dict[str, str] | None:
        return match_path(self.path, path)


type AnyEndpoint = MethodEndpoint | StreamEndpoint | SocketEndpoint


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
