from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from itertools import chain
from types import FunctionType
from typing import Any, Unpack, overload

from fastapi_canon.routing import normalize_raises

from .connection import Limits
from .endpoints import (
    AnyEndpoint,
    MethodEndpoint,
    SocketEndpoint,
    StreamEndpoint,
)
from .errors import ProtocolDefinitionError
from .namespace import (
    WebSocketNamespace,
    endpoint_path_variables,
    request_name,
)
from .options import (
    DefinitionOptions,
    EndpointOptions,
    SocketOptions,
    check_option_names,
)
from .protocol import (
    MethodDefinition,
    ServiceProtocol,
    SocketDefinition,
    StreamDefinition,
    SubscriptionDefinition,
    check_path_inputs,
    check_path_model,
)


class ServiceDefinition:
    def __init__(self, **options: Unpack[DefinitionOptions]) -> None:
        check_option_names(options, DefinitionOptions.__optional_keys__)
        self._version = _service_version(options.get("version", 1))
        self._middleware = tuple(options.get("middleware", ()))
        self._limits = options.get("limits") or Limits()
        self._endpoints: list[AnyEndpoint] = []
        self._namespaces: set[WebSocketNamespace] = set()
        self._mounted_streams: set[FunctionType] = set()
        self._mounted_sockets: set[FunctionType] = set()
        self._protocol: ServiceProtocol | None = None

    @property
    def version(self) -> int:
        return self._version

    @property
    def endpoints(self) -> tuple[AnyEndpoint, ...]:
        return tuple(self._endpoints)

    @property
    def protocol(self) -> ServiceProtocol:
        return self.freeze()

    @overload
    def socket(
        self,
        path: str,
        /,
        *,
        namespaces: Sequence[WebSocketNamespace],
        **options: Unpack[SocketOptions],
    ) -> MethodEndpoint: ...

    @overload
    def socket(
        self,
        path: str,
        handler: Callable[..., Any],
        /,
        **options: Unpack[EndpointOptions],
    ) -> SocketEndpoint: ...

    def socket(
        self,
        path: str,
        handler: Callable[..., Any] | None = None,
        /,
        *,
        namespaces: Sequence[WebSocketNamespace] | None = None,
        **options: Unpack[SocketOptions],
    ) -> MethodEndpoint | SocketEndpoint:
        check_option_names(options, SocketOptions.__optional_keys__)
        if handler is None:
            if namespaces is None:
                raise ProtocolDefinitionError(
                    "socket() needs namespaces=... or a @router.socket() handler"
                )
            return self._namespace_socket(path, namespaces, options)
        if namespaces is not None:
            raise ProtocolDefinitionError(
                "socket() accepts either namespaces=... or a socket handler"
            )
        if options.get("path_model") is not None:
            raise ProtocolDefinitionError(
                "path_model only applies to JSON-RPC sockets mounted with "
                "namespaces=..."
            )
        return self._handler_socket(path, handler, options)

    def stream(
        self,
        path: str,
        stream: Callable[..., Any],
        /,
        **options: Unpack[EndpointOptions],
    ) -> StreamEndpoint:
        check_option_names(options, EndpointOptions.__optional_keys__)
        variables = self._declare(path, options)
        marker = getattr(stream, "__canon_stream__", None)
        if not isinstance(stream, FunctionType) or marker is None:
            raise ProtocolDefinitionError(
                "stream() expects a function decorated by @router.stream"
            )
        if stream in self._mounted_streams:
            raise ProtocolDefinitionError("A WebSocket stream can only be mounted once")
        namespace, _ = marker
        definition = next(item for item in namespace.streams if item.function is stream)
        check_path_inputs(
            definition.path_model,
            variables,
            path,
            kind=f"binary stream {definition.name}",
        )
        limits = options.get("limits")
        endpoint = StreamEndpoint(
            self,
            _name_for(path, options),
            path,
            definition,
            limits if limits is not None else self._limits,
            options.get("subprotocol"),
            options.get("summary"),
            variables,
            normalize_raises(options.get("raises", ()), parameter="raises"),
            self._endpoint_middleware(options),
        )
        self._endpoints.append(endpoint)
        self._namespaces.add(namespace)
        self._mounted_streams.add(stream)
        return endpoint

    def freeze(self) -> ServiceProtocol:
        if self._protocol is not None:
            return self._protocol
        methods: list[MethodDefinition] = []
        subscriptions: list[SubscriptionDefinition] = []
        streams: list[StreamDefinition] = []
        sockets: list[SocketDefinition] = []
        owners: dict[str, str] = {}
        for endpoint in self.endpoints:
            match endpoint:
                case MethodEndpoint():
                    for namespace in endpoint.namespaces:
                        protocol = namespace.freeze()
                        methods.extend(
                            replace(item, server=endpoint.name)
                            for item in protocol.methods
                        )
                        subscriptions.extend(
                            replace(item, server=endpoint.name)
                            for item in protocol.subscriptions
                        )
                        for item in chain[MethodDefinition | SubscriptionDefinition](
                            protocol.methods, protocol.subscriptions
                        ):
                            _unique_name(owners, item.name, namespace.name)
                case StreamEndpoint():
                    namespace = endpoint.stream.function.__dict__["__canon_stream__"][0]
                    namespace.freeze()
                    _unique_name(owners, endpoint.stream.name, namespace.name)
                    streams.append(replace(endpoint.stream, server=endpoint.name))
                case SocketEndpoint():
                    definition = endpoint.socket
                    namespace = definition.function.__dict__["__canon_socket__"][0]
                    namespace.freeze()
                    _unique_name(owners, definition.name, namespace.name)
                    sockets.append(replace(definition, server=endpoint.name))
        _check_namespaces(set(owners))
        duplicate_requests = {
            name
            for name, count in Counter(m.request_name for m in methods).items()
            if count > 1
        }
        methods = [_distinct_request(m, duplicate_requests) for m in methods]
        self._protocol = ServiceProtocol(
            methods=methods,
            subscriptions=subscriptions,
            streams=streams,
            sockets=sockets,
            version=self.version,
        )
        return self._protocol

    def ensure_mutable(self) -> None:
        if self._protocol is not None:
            raise ProtocolDefinitionError(
                "ServiceDefinition is frozen because its protocol was already "
                "materialized"
            )

    def _namespace_socket(
        self,
        path: str,
        namespaces: Sequence[WebSocketNamespace],
        options: SocketOptions,
    ) -> MethodEndpoint:
        variables = self._declare(path, options)
        path_model = options.get("path_model")
        check_path_model(path_model, variables)
        self._check_namespaces(namespaces)
        limits = options.get("limits")
        endpoint = MethodEndpoint(
            self,
            _name_for(path, options),
            path,
            tuple(namespaces),
            limits if limits is not None else self._limits,
            options.get("subprotocol"),
            options.get("summary"),
            variables,
            path_model,
            self._endpoint_middleware(options),
        )
        self._endpoints.append(endpoint)
        self._namespaces.update(namespaces)
        return endpoint

    def _handler_socket(
        self,
        path: str,
        handler: Callable[..., Any],
        options: EndpointOptions,
    ) -> SocketEndpoint:
        self.ensure_mutable()
        marker = getattr(handler, "__canon_socket__", None)
        if not isinstance(handler, FunctionType) or marker is None:
            raise ProtocolDefinitionError(
                "socket() expects a function decorated by @router.socket()"
            )
        variables = self._declare(path, options)
        if handler in self._mounted_sockets:
            raise ProtocolDefinitionError(
                "A WebSocket handler can only be mounted once"
            )
        namespace, _ = marker
        definition = next(
            item for item in namespace.sockets if item.function is handler
        )
        if definition.message_parameter in variables:
            raise ProtocolDefinitionError(
                "The socket message parameter cannot also be a path variable"
            )
        check_path_inputs(
            definition.path_model, variables, path, kind=f"socket {definition.name}"
        )
        limits = options.get("limits")
        endpoint = SocketEndpoint(
            self,
            _name_for(path, options),
            path,
            definition,
            limits if limits is not None else self._limits,
            options.get("subprotocol"),
            options.get("summary"),
            variables,
            normalize_raises(options.get("raises", ()), parameter="raises"),
            self._endpoint_middleware(options),
        )
        self._endpoints.append(endpoint)
        self._namespaces.add(namespace)
        self._mounted_sockets.add(handler)
        return endpoint

    def _declare(self, path: str, options: EndpointOptions) -> tuple[str, ...]:
        self.ensure_mutable()
        return _validate_endpoint(
            self._endpoints,
            path,
            options.get("name"),
            subprotocol=options.get("subprotocol"),
        )

    def _endpoint_middleware(self, options: EndpointOptions) -> tuple[Any, ...]:
        return (*self._middleware, *options.get("middleware", ()))

    def _check_namespaces(self, namespaces: Sequence[WebSocketNamespace]) -> None:
        if not namespaces:
            raise ProtocolDefinitionError("WebSockets need at least one namespace")
        if any(
            not isinstance(namespace, WebSocketNamespace) for namespace in namespaces
        ):
            raise ProtocolDefinitionError(
                "WebSockets accept WebSocketNamespace objects"
            )
        if any(namespace in self._namespaces for namespace in namespaces):
            raise ProtocolDefinitionError(
                "A WebSocket namespace can only be mounted once"
            )


def endpoint_name_for_path(path: str) -> str:
    value = re.sub(r"[{}]", "", path)
    value = re.sub(r"[^A-Za-z0-9_-]+", "_", value).strip("_")
    return f"websocket_{value}" if value else "websocket_root"


def _service_version(version: object) -> int:
    if not isinstance(version, int) or version < 1:
        raise ProtocolDefinitionError(
            "WebSocket service version must be a positive integer"
        )
    return version


def _name_for(path: str, options: EndpointOptions) -> str:
    name = options.get("name")
    return name if name is not None else _endpoint_name(path)


def _validate_endpoint(
    endpoints: Sequence[AnyEndpoint],
    path: str,
    name: str | None,
    *,
    subprotocol: str | None,
) -> tuple[str, ...]:
    variables = endpoint_path_variables(path)
    endpoint_name = name or _endpoint_name(path)
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", endpoint_name) is None:
        raise ProtocolDefinitionError(
            f"Invalid WebSocket endpoint name: {endpoint_name!r}"
        )
    if subprotocol is not None and (
        not isinstance(subprotocol, str) or not subprotocol
    ):
        raise ProtocolDefinitionError(
            "WebSocket subprotocol must be a non-empty string"
        )
    normalized = re.sub(r"{[^{}]+}", "{}", path)
    if any(e.name == endpoint_name for e in endpoints):
        raise ProtocolDefinitionError(
            f"Duplicate WebSocket endpoint name: {endpoint_name}"
        )
    if any(re.sub(r"{[^{}]+}", "{}", e.path) == normalized for e in endpoints):
        raise ProtocolDefinitionError(f"Duplicate WebSocket endpoint path: {path}")
    return variables


def _endpoint_name(path: str) -> str:
    for segment in reversed(path.split("/")):
        if segment and "{" not in segment:
            return segment
    raise ProtocolDefinitionError("Cannot derive endpoint name; pass name=...")


def _check_namespaces(names: set[str]) -> None:
    for name in names:
        parts = name.split(".")
        for index in range(1, len(parts)):
            prefix = ".".join(parts[:index])
            if prefix in names:
                raise ProtocolDefinitionError(
                    f"WebSocket name {prefix!r} is both an operation and a namespace"
                )


def _unique_name(owners: dict[str, str], name: str, namespace: str) -> None:
    if name in owners:
        raise ProtocolDefinitionError(
            f"Duplicate WebSocket name: {name} "
            f"(namespaces {owners[name]!r} and {namespace!r})"
        )
    owners[name] = namespace


def _distinct_request(
    method: MethodDefinition, duplicates: set[str]
) -> MethodDefinition:
    if method.request_name not in duplicates:
        return method
    return replace(method, request_name=request_name(method.name))
