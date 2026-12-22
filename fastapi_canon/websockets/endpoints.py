from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, Unpack
from urllib.parse import unquote

from pydantic import BaseModel

from .connection import (
    Limits,
    RpcBeforeAccept,
    RpcRejections,
    RpcWebSocket,
    chain_rejections,
)
from .dependencies import resolver_with_context
from .drain import RpcDrain
from .errors import RpcErrorBinding, RpcErrorMapper, contract_rejections
from .middleware import RpcMiddlewareLike
from .namespace import WebSocketNamespace
from .options import ServeOptions, ServerOptions, check_option_names
from .protocol import RpcProtocol, RpcSocketDefinition, RpcStreamDefinition
from .server import RpcServer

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
    def rejects(self) -> tuple[RpcErrorBinding[Any], ...]:
        """Handshake rejections every endpoint of the service declares."""

    @property
    def drain(self) -> RpcDrain:
        """Drain that tracks the service's connections."""

    def freeze(self) -> RpcProtocol:
        """Materialize and return the service protocol."""

    async def serve_endpoint(
        self, endpoint: RpcAnyEndpoint, socket: RpcWebSocket, options: ServeOptions
    ) -> None:
        """Serve one connection on one of the service's endpoints."""


@dataclass(frozen=True, slots=True, eq=False)
class RpcEndpoint[ContextT]:
    service: RpcService
    name: str
    path: str
    namespaces: tuple[WebSocketNamespace, ...]
    error_mapper: RpcErrorMapper | None
    limits: Limits
    subprotocol: str | None
    summary: str | None
    path_variables: tuple[str, ...]
    before_accept: RpcBeforeAccept | None = None
    path_model: type[BaseModel] | None = None
    context: type[ContextT] | None = None
    rejects: tuple[RpcErrorBinding[Any], ...] = ()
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

    async def serve(
        self, socket: RpcWebSocket, options: ServeOptions | None = None
    ) -> None:
        await self.service.serve_endpoint(
            self, socket, ServeOptions() if options is None else options
        )

    def create_server(self, **options: Unpack[ServerOptions]) -> RpcServer:
        check_option_names(options, ServerOptions.__optional_keys__)
        error_mapper = options.get("error_mapper")
        limits = options.get("limits")
        return RpcServer.from_protocol(
            self.protocol,
            resolver=resolver_with_context(
                options.get("resolver"), options.get("context")
            ),
            error_mapper=error_mapper
            if error_mapper is not None
            else self.error_mapper,
            limits=limits if limits is not None else self.limits,
            middleware=(*options.get("middleware", ()), *self.middleware),
            endpoint=self,
        )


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
    before_accept: RpcBeforeAccept | None = None
    error_mapper: RpcErrorMapper | None = None
    context: type[ContextT] | None = None
    rejects: tuple[RpcErrorBinding[Any], ...] = ()
    middleware: tuple[RpcMiddlewareLike, ...] = ()

    def match(self, path: str) -> dict[str, str] | None:
        return match_path(self.path, path)

    async def serve(
        self, socket: RpcWebSocket, options: ServeOptions | None = None
    ) -> None:
        await self.service.serve_endpoint(
            self, socket, ServeOptions() if options is None else options
        )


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
    before_accept: RpcBeforeAccept | None = None
    context: type[ContextT] | None = None
    rejects: tuple[RpcErrorBinding[Any], ...] = ()
    middleware: tuple[RpcMiddlewareLike, ...] = ()

    def match(self, path: str) -> dict[str, str] | None:
        return match_path(self.path, path)

    async def serve(
        self, socket: RpcWebSocket, options: ServeOptions | None = None
    ) -> None:
        await self.service.serve_endpoint(
            self, socket, ServeOptions() if options is None else options
        )


type RpcAnyEndpoint = RpcEndpoint[Any] | RpcStreamEndpoint[Any] | RpcSocketEndpoint[Any]


def endpoint_options(endpoint: RpcAnyEndpoint, options: ServeOptions) -> ServeOptions:
    match endpoint:
        case RpcEndpoint() | RpcStreamEndpoint():
            error_mapper = options.error_mapper or endpoint.error_mapper
        case RpcSocketEndpoint():
            error_mapper = options.error_mapper
    return replace(
        options,
        error_mapper=error_mapper,
        limits=options.limits if options.limits is not None else endpoint.limits,
        before_accept=options.before_accept or endpoint.before_accept,
        rejections=chain_rejections(options.rejections, endpoint_rejections(endpoint)),
    )


def endpoint_rejections(endpoint: RpcAnyEndpoint) -> RpcRejections | None:
    return chain_rejections(
        contract_rejections(endpoint.rejects),
        contract_rejections(endpoint.service.rejects),
    )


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
