from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Protocol
from urllib.parse import unquote

from fastapi import FastAPI
from fastapi.params import Depends
from pydantic import BaseModel

from fastapi_canon.error import AnyError
from fastapi_canon.routing import AdmissionDependency

from .closing import MAX_CLOSE_REASON_BYTES
from .connection import Limits
from .errors import ProtocolDefinitionError
from .groups import OperationGroup
from .middleware import Middleware
from .protocol import (
    MethodDefinition,
    ServiceProtocol,
    SocketDefinition,
    StreamDefinition,
    SubscriptionDefinition,
)
from .websocket import WebSocket

ENDPOINT_ATTRIBUTE = "__canon_endpoint__"
DEFAULT_ENDPOINT_NAME_ATTRIBUTE = "__canon_default_endpoint_name__"
SOURCE_GROUP_ATTRIBUTE = "__canon_source_groups__"
_CONTRACT_VERSION_STATE_KEY = "_fastapi_canon_websocket_contract_version"


class EndpointService(Protocol):
    @property
    def version(self) -> int:
        """Contract version, or 1 when none is stated."""

    @property
    def stated_version(self) -> int | None:
        """Contract version passed as version=, if any."""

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
    groups: tuple[OperationGroup, ...]
    limits: Limits
    subprotocol: str | None
    summary: str | None
    path_variables: tuple[str, ...]
    path_model: type[BaseModel] | None = None
    middleware: tuple[Middleware, ...] = ()
    raises: tuple[AnyError, ...] = ()
    declaration: WebSocket | None = None
    _protocol: ServiceProtocol | None = field(default=None, init=False, repr=False)

    @property
    def protocol(self) -> ServiceProtocol:
        if self._protocol is not None:
            return self._protocol
        self.service.freeze()
        service_protocol = self.service.protocol
        methods = tuple(
            self._inherit(method)
            for method in service_protocol.methods
            if method.connection == self.name
        )
        subscriptions = tuple(
            self._inherit(subscription)
            for subscription in service_protocol.subscriptions
            if subscription.connection == self.name
        )
        protocol = ServiceProtocol(
            methods=methods,
            subscriptions=subscriptions,
            version=self.service.version,
        )
        object.__setattr__(self, "_protocol", protocol)
        return protocol

    def _inherit[T: (MethodDefinition, SubscriptionDefinition)](
        self, operation: T
    ) -> T:
        if not self.raises:
            return operation
        return replace(operation, raises=self.errors_for(operation.raises))

    def errors_for(self, local: tuple[AnyError, ...]) -> tuple[AnyError, ...]:
        return tuple(dict.fromkeys((*self.raises, *local)))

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


def mounted_errors(
    endpoint: AnyEndpoint, dependencies: Sequence[Depends]
) -> tuple[AnyError, ...]:
    inherited: list[AnyError] = []
    for dependency in dependencies:
        if isinstance(dependency, AdmissionDependency):
            inherited.extend(dependency.operation_errors)
    errors = tuple(dict.fromkeys((*inherited, *endpoint.raises)))
    if isinstance(endpoint, (StreamEndpoint, SocketEndpoint)):
        for error in errors:
            if len(error.code.encode("utf-8")) > MAX_CLOSE_REASON_BYTES:
                msg = (
                    f"WebSocket close reason {error.code!r} on {endpoint.path!r} "
                    f"exceeds {MAX_CLOSE_REASON_BYTES} UTF-8 bytes"
                )
                raise ProtocolDefinitionError(msg)
    return errors


def route_name(endpoint: AnyEndpoint) -> str:
    match endpoint:
        case StreamEndpoint():
            return endpoint.stream.name
        case SocketEndpoint():
            return endpoint.socket.name
        case MethodEndpoint():
            return endpoint.name


def install_contract_version(app: FastAPI, settings: WebSocket) -> None:
    setattr(app.state, _CONTRACT_VERSION_STATE_KEY, settings.version)


def contract_version(app: FastAPI, endpoints: Sequence[AnyEndpoint]) -> int:
    default = getattr(app.state, _CONTRACT_VERSION_STATE_KEY, None)
    paths: dict[int, str] = {}
    for endpoint in endpoints:
        stated = endpoint.service.stated_version
        version = default if stated is None else stated
        if version is not None:
            paths.setdefault(version, endpoint.path)
    if len(paths) > 1:
        used = ", ".join(
            f"{version} at {path!r}" for version, path in sorted(paths.items())
        )
        raise ProtocolDefinitionError(
            f"WebSocket connections use different contract versions: {used}"
        )
    return next(iter(paths), 1)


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
