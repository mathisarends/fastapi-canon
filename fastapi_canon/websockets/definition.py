from __future__ import annotations

import re
import warnings
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from itertools import chain
from types import FunctionType, NoneType
from typing import TYPE_CHECKING, Any, Unpack, overload

from fastapi_canon.error.catalog import app_registry

from .connection import Limits, RpcRejection, RpcWebSocket
from .contract import (
    RpcContract,
    ServerVariable,
    ServerVariableName,
    contract_from_endpoints,
)
from .drain import RpcDrain
from .endpoints import (
    RpcAnyEndpoint,
    RpcEndpoint,
    RpcSocketEndpoint,
    RpcStreamEndpoint,
)
from .errors import (
    ProtocolDefinitionError,
    RpcError,
    RpcErrorBinding,
    RpcLookupError,
    declaration_of,
    rejecting_contracts,
)
from .namespace import (
    WebSocketNamespace,
    endpoint_path_variables,
    request_name,
)
from .options import (
    DefinitionOptions,
    EndpointOptions,
    RpcSocketOptions,
    ServeOptions,
    StreamOptions,
    check_option_names,
)
from .protocol import (
    RpcMethodDefinition,
    RpcProtocol,
    RpcSocketDefinition,
    RpcStreamDefinition,
    RpcSubscriptionDefinition,
    check_path_inputs,
    check_path_model,
)
from .runtime import serve

if TYPE_CHECKING:
    from fastapi import FastAPI


class RpcDefinition:
    def __init__(self, **options: Unpack[DefinitionOptions]) -> None:
        check_option_names(options, DefinitionOptions.__optional_keys__)
        self._version = _service_version(options.get("version", 1))
        self._error_mapper = options.get("error_mapper")
        self._middleware = tuple(options.get("middleware", ()))
        self._limits = options.get("limits") or Limits()
        self.drain = options.get("drain") or RpcDrain()
        self._rejects = rejecting_contracts(options.get("rejects", ()), "RpcDefinition")
        self._endpoints: list[RpcAnyEndpoint] = []
        self._namespaces: set[WebSocketNamespace] = set()
        self._mounted_streams: set[FunctionType] = set()
        self._mounted_sockets: set[FunctionType] = set()
        self._protocol: RpcProtocol | None = None

    @property
    def version(self) -> int:
        return self._version

    @property
    def endpoints(self) -> tuple[RpcAnyEndpoint, ...]:
        return tuple(self._endpoints)

    @property
    def protocol(self) -> RpcProtocol:
        return self.freeze()

    @property
    def rejects(self) -> tuple[RpcErrorBinding[Any], ...]:
        return self._rejects

    @overload
    def socket(
        self,
        path: str,
        /,
        *,
        namespaces: Sequence[WebSocketNamespace],
        context: type[None] = NoneType,
        **options: Unpack[RpcSocketOptions],
    ) -> RpcEndpoint[None]: ...

    @overload
    def socket[ContextT](
        self,
        path: str,
        /,
        *,
        namespaces: Sequence[WebSocketNamespace],
        context: type[ContextT],
        **options: Unpack[RpcSocketOptions],
    ) -> RpcEndpoint[ContextT]: ...

    @overload
    def socket(
        self,
        path: str,
        handler: Callable[..., Any],
        /,
        *,
        context: type[None] = NoneType,
        **options: Unpack[EndpointOptions],
    ) -> RpcSocketEndpoint[None]: ...

    @overload
    def socket[ContextT](
        self,
        path: str,
        handler: Callable[..., Any],
        /,
        *,
        context: type[ContextT],
        **options: Unpack[EndpointOptions],
    ) -> RpcSocketEndpoint[ContextT]: ...

    def socket(
        self,
        path: str,
        handler: Callable[..., Any] | None = None,
        /,
        *,
        namespaces: Sequence[WebSocketNamespace] | None = None,
        context: type[Any] = NoneType,
        **options: Unpack[RpcSocketOptions],
    ) -> RpcEndpoint[Any] | RpcSocketEndpoint[Any]:
        check_option_names(options, RpcSocketOptions.__optional_keys__)
        if handler is None:
            if namespaces is None:
                raise ProtocolDefinitionError(
                    "rpc.socket() needs namespaces=... or a @router.socket() handler"
                )
            return self._rpc_socket(path, namespaces, context=context, options=options)
        if namespaces is not None:
            raise ProtocolDefinitionError(
                "rpc.socket() accepts either namespaces=... or a socket handler"
            )
        if (
            options.get("error_mapper") is not None
            or options.get("path_model") is not None
        ):
            raise ProtocolDefinitionError(
                "error_mapper and path_model only apply "
                "to JSON-RPC sockets mounted with namespaces=..."
            )
        return self._handler_socket(path, handler, context=context, options=options)

    def _rpc_socket(
        self,
        path: str,
        namespaces: Sequence[WebSocketNamespace],
        *,
        context: type[Any],
        options: RpcSocketOptions,
    ) -> RpcEndpoint[Any]:
        variables = self._declare(path, options, context)
        path_model = options.get("path_model")
        check_path_model(path_model, variables)
        self._check_namespaces(namespaces)
        error_mapper = options.get("error_mapper")
        limits = options.get("limits")
        endpoint = RpcEndpoint(
            self,
            _name_for(path, options),
            path,
            tuple(namespaces),
            error_mapper if error_mapper is not None else self._error_mapper,
            limits if limits is not None else self._limits,
            options.get("subprotocol"),
            options.get("summary"),
            variables,
            options.get("before_accept"),
            path_model,
            None if context is NoneType else context,
            rejecting_contracts(options.get("rejects", ()), f"RPC socket {path!r}"),
            self._endpoint_middleware(options),
        )
        self._endpoints.append(endpoint)
        self._namespaces.update(namespaces)
        return endpoint

    @overload
    def stream(
        self,
        path: str,
        stream: Callable[..., Any],
        /,
        *,
        context: type[None] = NoneType,
        **options: Unpack[StreamOptions],
    ) -> RpcStreamEndpoint[None]: ...

    @overload
    def stream[ContextT](
        self,
        path: str,
        stream: Callable[..., Any],
        /,
        *,
        context: type[ContextT],
        **options: Unpack[StreamOptions],
    ) -> RpcStreamEndpoint[ContextT]: ...

    def stream(
        self,
        path: str,
        stream: Callable[..., Any],
        /,
        *,
        context: type[Any] = NoneType,
        **options: Unpack[StreamOptions],
    ) -> RpcStreamEndpoint[Any]:
        check_option_names(options, StreamOptions.__optional_keys__)
        variables = self._declare(path, options, context)
        marker = getattr(stream, "__canon_stream__", None)
        if not isinstance(stream, FunctionType) or marker is None:
            raise ProtocolDefinitionError(
                "rpc.stream() expects a function decorated by @router.stream"
            )
        if stream in self._mounted_streams:
            raise ProtocolDefinitionError("An RPC stream can only be mounted once")
        namespace, _ = marker
        definition = next(item for item in namespace.streams if item.function is stream)
        check_path_inputs(
            definition.path_model,
            variables,
            path,
            kind=f"binary stream {definition.name}",
        )
        error_mapper = options.get("error_mapper")
        limits = options.get("limits")
        endpoint = RpcStreamEndpoint(
            self,
            _name_for(path, options),
            path,
            definition,
            limits if limits is not None else self._limits,
            options.get("subprotocol"),
            options.get("summary"),
            variables,
            options.get("before_accept"),
            error_mapper if error_mapper is not None else self._error_mapper,
            None if context is NoneType else context,
            rejecting_contracts(options.get("rejects", ()), f"RPC stream {path!r}"),
            self._endpoint_middleware(options),
        )
        self._endpoints.append(endpoint)
        self._namespaces.add(namespace)
        self._mounted_streams.add(stream)
        return endpoint

    def endpoint(self, name: str) -> RpcAnyEndpoint:
        for endpoint in self.endpoints:
            if endpoint.name == name:
                return endpoint
        raise RpcLookupError(
            f"Unknown RPC endpoint {name!r}; known endpoints: "
            + ", ".join(e.name for e in self.endpoints)
        )

    def contract(
        self,
        *,
        title: str,
        base_url: str,
        description: str = "Typed JSON-RPC API.",
        variables: Mapping[ServerVariableName, ServerVariable] | None = None,
        app: FastAPI | None = None,
    ) -> RpcContract:
        contract = contract_from_endpoints(
            self.endpoints,
            self.freeze(),
            title=title,
            base_url=base_url,
            description=description,
            variables=variables,
        )
        return (
            contract.with_error_catalog(app_registry(app))
            if app is not None
            else contract
        )

    def freeze(self) -> RpcProtocol:
        if self._protocol is not None:
            return self._protocol
        methods: list[RpcMethodDefinition] = []
        subscriptions: list[RpcSubscriptionDefinition] = []
        streams: list[RpcStreamDefinition] = []
        sockets: list[RpcSocketDefinition] = []
        owners: dict[str, str] = {}
        errors: dict[str, type[RpcError]] = {}
        for endpoint in self.endpoints:
            match endpoint:
                case RpcEndpoint():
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
                        _collect_operations(
                            protocol, namespace.name, owners=owners, errors=errors
                        )
                case RpcStreamEndpoint():
                    namespace = endpoint.stream.function.__dict__["__canon_stream__"][0]
                    namespace.freeze()
                    _unique_name(owners, endpoint.stream.name, namespace.name)
                    streams.append(replace(endpoint.stream, server=endpoint.name))
                case RpcSocketEndpoint():
                    definition = endpoint.socket
                    namespace = definition.function.__dict__["__canon_socket__"][0]
                    namespace.freeze()
                    _unique_name(owners, definition.name, namespace.name)
                    sockets.append(replace(definition, server=endpoint.name))
        _warn_shared_codes(errors.values())
        _check_namespaces(set(owners))
        duplicate_requests = {
            name
            for name, count in Counter(m.request_name for m in methods).items()
            if count > 1
        }
        methods = [_distinct_request(m, duplicate_requests) for m in methods]
        self._protocol = RpcProtocol(
            methods=methods,
            subscriptions=subscriptions,
            streams=streams,
            sockets=sockets,
            version=self.version,
        )
        return self._protocol

    async def serve(
        self,
        socket: RpcWebSocket,
        options: ServeOptions | None = None,
        *,
        root_path: str = "",
    ) -> None:
        path = socket.handshake.path
        if root_path and path.startswith(root_path):
            path = path[len(root_path) :] or "/"
        matched = self.match(path)
        if matched is None:
            await socket.reject(RpcRejection.NOT_FOUND, "Not found")
        else:
            selected = ServeOptions() if options is None else options
            await serve(matched[0], socket, selected)

    async def serve_endpoint(
        self, endpoint: RpcAnyEndpoint, socket: RpcWebSocket, options: ServeOptions
    ) -> None:
        await serve(endpoint, socket, options)

    def match(self, path: str) -> tuple[RpcAnyEndpoint, dict[str, str]] | None:
        ordered = sorted(
            enumerate(self.endpoints), key=lambda item: ("{" in item[1].path, item[0])
        )
        for _, endpoint in ordered:
            values = endpoint.match(path)
            if values is not None:
                return endpoint, values
        return None

    def ensure_mutable(self) -> None:
        if self._protocol is not None:
            raise ProtocolDefinitionError(
                "RpcDefinition is frozen because its protocol was already materialized"
            )

    def _handler_socket(
        self,
        path: str,
        handler: Callable[..., Any],
        *,
        context: type[Any],
        options: EndpointOptions,
    ) -> RpcSocketEndpoint[Any]:
        self.ensure_mutable()
        marker = getattr(handler, "__canon_socket__", None)
        if not isinstance(handler, FunctionType) or marker is None:
            raise ProtocolDefinitionError(
                "rpc.socket() expects a function decorated by @router.socket()"
            )
        variables = self._declare(path, options, context)
        if handler in self._mounted_sockets:
            raise ProtocolDefinitionError(
                "An RPC socket handler can only be mounted once"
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
        endpoint = RpcSocketEndpoint(
            self,
            _name_for(path, options),
            path,
            definition,
            limits if limits is not None else self._limits,
            options.get("subprotocol"),
            options.get("summary"),
            variables,
            options.get("before_accept"),
            None if context is NoneType else context,
            rejecting_contracts(options.get("rejects", ()), f"RPC socket {path!r}"),
            self._endpoint_middleware(options),
        )
        self._endpoints.append(endpoint)
        self._namespaces.add(namespace)
        self._mounted_sockets.add(handler)
        return endpoint

    def _declare(
        self, path: str, options: EndpointOptions, context: object
    ) -> tuple[str, ...]:
        self.ensure_mutable()
        variables = _validate_endpoint(
            self._endpoints,
            path,
            options.get("name"),
            subprotocol=options.get("subprotocol"),
        )
        if context is not None and not isinstance(context, type):
            raise ProtocolDefinitionError(
                f"RPC endpoint context must be a class, got {context!r}"
            )
        return variables

    def _endpoint_middleware(self, options: EndpointOptions) -> tuple[Any, ...]:
        return (*self._middleware, *options.get("middleware", ()))

    def _check_namespaces(self, namespaces: Sequence[WebSocketNamespace]) -> None:
        if not namespaces:
            raise ProtocolDefinitionError("RPC sockets need at least one namespace")
        if any(
            not isinstance(namespace, WebSocketNamespace) for namespace in namespaces
        ):
            raise ProtocolDefinitionError(
                "RPC sockets accept WebSocketNamespace objects"
            )
        if any(namespace in self._namespaces for namespace in namespaces):
            raise ProtocolDefinitionError(
                "A WebSocket namespace can only be mounted once"
            )


def endpoint_name_for_path(path: str) -> str:
    value = re.sub(r"[{}]", "", path)
    value = re.sub(r"[^A-Za-z0-9_-]+", "_", value).strip("_")
    return f"rpc_{value}" if value else "rpc_root"


def _service_version(version: object) -> int:
    if not isinstance(version, int) or version < 1:
        raise ProtocolDefinitionError("RPC service version must be a positive integer")
    return version


def _name_for(path: str, options: EndpointOptions) -> str:
    name = options.get("name")
    return name if name is not None else _endpoint_name(path)


def _validate_endpoint(
    endpoints: Sequence[RpcAnyEndpoint],
    path: str,
    name: str | None,
    *,
    subprotocol: str | None,
) -> tuple[str, ...]:
    variables = endpoint_path_variables(path)
    endpoint_name = name or _endpoint_name(path)
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", endpoint_name) is None:
        raise ProtocolDefinitionError(f"Invalid RPC endpoint name: {endpoint_name!r}")
    if subprotocol is not None and (
        not isinstance(subprotocol, str) or not subprotocol
    ):
        raise ProtocolDefinitionError("RPC subprotocol must be a non-empty string")
    normalized = re.sub(r"{[^{}]+}", "{}", path)
    if any(e.name == endpoint_name for e in endpoints):
        raise ProtocolDefinitionError(f"Duplicate RPC endpoint name: {endpoint_name}")
    if any(re.sub(r"{[^{}]+}", "{}", e.path) == normalized for e in endpoints):
        raise ProtocolDefinitionError(f"Duplicate RPC endpoint path: {path}")
    return variables


def _endpoint_name(path: str) -> str:
    for segment in reversed(path.split("/")):
        if segment and "{" not in segment:
            return segment
    raise ProtocolDefinitionError("Cannot derive endpoint name; pass name=...")


def _collect_operations(
    protocol: RpcProtocol,
    namespace: str,
    *,
    owners: dict[str, str],
    errors: dict[str, type[RpcError]],
) -> None:
    operations = tuple(
        chain[RpcMethodDefinition | RpcSubscriptionDefinition](
            protocol.methods, protocol.subscriptions
        )
    )
    for item in operations:
        _unique_name(owners, item.name, namespace)
    for method in operations:
        for error in method.raises:
            previous = errors.get(error.code)
            if previous is not None and declaration_of(previous) is not declaration_of(
                error
            ):
                raise ProtocolDefinitionError(f"Duplicate RPC error code: {error.code}")
            errors[error.code] = error


def _warn_shared_codes(errors: Iterable[type[RpcError]]) -> None:
    numeric_codes: dict[int, list[str]] = {}
    for error in errors:
        numeric_codes.setdefault(error.rpc_code, []).append(error.code)
    for rpc_code, codes in numeric_codes.items():
        if rpc_code != -32000 and len(codes) > 1:
            warnings.warn(
                f"RPC errors {', '.join(sorted(codes))} share rpc_code {rpc_code}; "
                "clients should use data.code",
                RuntimeWarning,
                stacklevel=3,
            )


def _check_namespaces(names: set[str]) -> None:
    for name in names:
        parts = name.split(".")
        for index in range(1, len(parts)):
            prefix = ".".join(parts[:index])
            if prefix in names:
                raise ProtocolDefinitionError(
                    f"RPC name {prefix!r} is both an operation and a namespace"
                )


def _unique_name(owners: dict[str, str], name: str, namespace: str) -> None:
    if name in owners:
        raise ProtocolDefinitionError(
            f"Duplicate RPC name: {name} "
            f"(namespaces {owners[name]!r} and {namespace!r})"
        )
    owners[name] = namespace


def _distinct_request(
    method: RpcMethodDefinition, duplicates: set[str]
) -> RpcMethodDefinition:
    if method.request_name not in duplicates:
        return method
    return replace(method, request_name=request_name(method.name))
