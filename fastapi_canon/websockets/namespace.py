from __future__ import annotations

import inspect
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from math import isfinite
from types import FunctionType
from typing import Any, Literal, TypedDict, Unpack, overload

from fastapi.params import Depends

from fastapi_canon.error import Error, ErrorRegistry
from fastapi_canon.routing.gates import GateStep, Requirements, gate_errors, gate_steps
from fastapi_canon.websockets.connection import Limits, RpcRejections
from fastapi_canon.websockets.dependencies import (
    RpcResolverLike,
    RpcResolverScope,
    call_scope,
    resolver_with_context,
)
from fastapi_canon.websockets.drain import RpcDrain
from fastapi_canon.websockets.errors import (
    ProtocolDefinitionError,
    RpcError,
    RpcErrorDeclaration,
    RpcRejectionDeclaration,
    merge_error_declarations,
    rejecting_contracts,
)
from fastapi_canon.websockets.middleware import (
    RpcMiddlewareLike,
)
from fastapi_canon.websockets.protocol import (
    RpcProtocol,
    RpcSocketDefinition,
    RpcStreamDefinition,
    RpcSubscriptionDefinition,
    method_definition,
    socket_definition,
    stream_definition,
    stream_payload,
    subscription_definition,
)
from fastapi_canon.websockets.server import (
    RpcErrorMapper,
    RpcServer,
)
from fastapi_canon.websockets.sockets import (
    MessageType,
    SocketProtocol,
)
from fastapi_canon.websockets.streams import (
    BinaryInput,
    BinaryOutput,
)


class _TimeoutDefault(Enum):
    INHERIT = "inherit"


_INHERIT_TIMEOUT = _TimeoutDefault.INHERIT
type _Connection = Literal["shared", "dedicated"]


@dataclass(frozen=True, slots=True)
class WebSocketMethod:
    name: str
    function: FunctionType
    summary: str | None
    raises: tuple[type[RpcError], ...]
    resolver_scope: RpcResolverScope
    timeout_seconds: float | None = None
    _has_timeout: bool = False
    idempotent: bool = False
    params_name: str = ""
    gates: tuple[GateStep, ...] = ()

    @property
    def has_timeout(self) -> bool:
        return self._has_timeout


class WebSocketNamespace:
    def __init__(
        self,
        name: str = "",
        *,
        raises: Iterable[RpcErrorDeclaration] = (),
        resolver_scope: RpcResolverScope = call_scope,
        connection: _Connection = "shared",
    ) -> None:
        if not isinstance(name, str):
            raise ProtocolDefinitionError("RPC namespace must be a string")
        if connection not in ("shared", "dedicated"):
            raise ProtocolDefinitionError(
                'WebSocket namespace connection must be "shared" or "dedicated"'
            )
        self._name = normalize_namespace(name)
        if connection == "dedicated" and not self._name:
            raise ProtocolDefinitionError("A dedicated connection needs a namespace")
        self._connection = connection
        self.error_registry: ErrorRegistry | None = None
        self._raises: tuple[type[RpcError], ...] = ()
        self._raises = self.merge_raises(
            raises, owner=f"WebSocket namespace {self.name}"
        )
        if not callable(resolver_scope):
            raise ProtocolDefinitionError("RPC resolver scope must be callable")
        self._resolver_scope = resolver_scope
        self._routes: list[WebSocketMethod] = []
        self._subscriptions: list[RpcSubscriptionDefinition] = []
        self._streams: list[RpcStreamDefinition] = []
        self._sockets: list[RpcSocketDefinition] = []
        self._children: list[WebSocketNamespace] = []
        self._names: set[str] = set()
        self._protocol: RpcProtocol | None = None

    @property
    def name(self) -> str:
        return self._name

    @property
    def connection(self) -> _Connection:
        return self._connection

    @property
    def raises(self) -> tuple[type[RpcError], ...]:
        return self._raises

    @property
    def resolver_scope(self) -> RpcResolverScope:
        return self._resolver_scope

    @property
    def routes(self) -> tuple[WebSocketMethod, ...]:
        return tuple(self._routes)

    @property
    def subscriptions(self) -> tuple[RpcSubscriptionDefinition, ...]:
        return tuple(self._subscriptions)

    @property
    def streams(self) -> tuple[RpcStreamDefinition, ...]:
        return tuple(self._streams)

    @property
    def sockets(self) -> tuple[RpcSocketDefinition, ...]:
        return tuple(self._sockets)

    @property
    def children(self) -> tuple[WebSocketNamespace, ...]:
        return tuple(self._children)

    @property
    def protocol(self) -> RpcProtocol:
        return self.freeze()

    @overload
    def method[Handler: Callable[..., Any]](self, function: Handler, /) -> Handler: ...

    @overload
    def method[Handler: Callable[..., Any]](
        self,
        name: str | None = None,
        /,
        *,
        summary: str | None = None,
        raises: Iterable[RpcErrorDeclaration] = (),
        requires: Requirements = (),
        timeout_seconds: float | _TimeoutDefault | None = _INHERIT_TIMEOUT,
        idempotent: bool = False,
    ) -> Callable[[Handler], Handler]: ...

    def method(
        self,
        name: str | Callable[..., Any] | None = None,
        /,
        *,
        summary: str | None = None,
        raises: Iterable[RpcErrorDeclaration] = (),
        requires: Requirements = (),
        timeout_seconds: float | _TimeoutDefault | None = _INHERIT_TIMEOUT,
        idempotent: bool = False,
    ) -> Any:
        namespace = self
        namespace.ensure_mutable()
        if type(idempotent) is not bool:
            raise ProtocolDefinitionError("Method idempotent must be a bool")
        has_timeout = timeout_seconds is not _INHERIT_TIMEOUT
        if has_timeout and timeout_seconds is not None:
            _validate_timeout(timeout_seconds)
        if isinstance(name, FunctionType):
            return self.method(requires=requires, raises=raises)(name)
        if name is not None and not isinstance(name, str):
            raise ProtocolDefinitionError(
                "RPC method decorator expects a function or name"
            )
        local_name = None if name is None else _name(name, "method name")
        gates = gate_steps(requires)
        raises = (*gate_errors(gates), *raises)

        def decorate(function: FunctionType) -> FunctionType:
            namespace.validate_function(function, "method", coroutine=True)
            wire_name = join_rpc_name(namespace.name, local_name or function.__name__)
            merged_raises = namespace.merge_raises(
                raises,
                owner=f"RPC method {wire_name}",
            )
            namespace.reserve_name(wire_name)
            namespace._routes.append(
                WebSocketMethod(
                    wire_name,
                    function,
                    summary or _docstring_summary(function),
                    merged_raises,
                    namespace.resolver_scope,
                    timeout_seconds
                    if isinstance(timeout_seconds, (int, float))
                    else None,
                    has_timeout,
                    idempotent,
                    wire_name,
                    gates,
                )
            )
            return function

        return decorate

    @overload
    def stream[Handler: Callable[..., Any]](self, function: Handler, /) -> Handler: ...

    @overload
    def stream[Handler: Callable[..., Any]](
        self,
        name: str | None = None,
        /,
        *,
        content_type: str | None = None,
        input_content_type: str | None = None,
        summary: str | None = None,
        raises: Iterable[RpcErrorDeclaration] = (),
        requires: Requirements = (),
    ) -> Callable[[Handler], Handler]: ...

    def stream(
        self,
        name: str | Callable[..., Any] | None = None,
        /,
        *,
        content_type: str | None = None,
        input_content_type: str | None = None,
        summary: str | None = None,
        raises: Iterable[RpcErrorDeclaration] = (),
        requires: Requirements = (),
    ) -> Any:
        namespace = self
        namespace.ensure_mutable()
        if isinstance(name, FunctionType):
            return self.stream(requires=requires, raises=raises)(name)
        if name is not None and not isinstance(name, str):
            raise ProtocolDefinitionError(
                "RPC stream decorator expects a function or name"
            )
        if content_type is not None and (
            not isinstance(content_type, str) or not content_type
        ):
            raise ProtocolDefinitionError("RPC stream content_type cannot be empty")
        if input_content_type is not None and (
            not isinstance(input_content_type, str) or not input_content_type
        ):
            raise ProtocolDefinitionError(
                "RPC stream input_content_type cannot be empty"
            )

        gates = gate_steps(requires)
        raises = (*gate_errors(gates), *raises)

        def decorate(function: FunctionType) -> FunctionType:
            namespace.validate_function(function, "stream", coroutine=False)
            local = _name(name or function.__name__, "stream name")
            wire_name = join_rpc_name(namespace.name, local)
            if (
                inspect.isasyncgenfunction(function)
                and stream_payload(function) is not bytes
            ):
                if content_type is not None or input_content_type is not None:
                    raise ProtocolDefinitionError(
                        "Content types apply only to binary streams"
                    )
                merged_raises = namespace.merge_raises(
                    raises,
                    owner=f"RPC stream {wire_name}",
                )
                message_stream = subscription_definition(
                    name=wire_name,
                    function=function,
                    summary=summary or _docstring_summary(function),
                    resolver_scope=namespace.resolver_scope,
                    raises=merged_raises,
                    gates=gates,
                )
                if any(
                    item.dependency in (BinaryInput, BinaryOutput)
                    for item in message_stream.injected_parameters
                ):
                    raise ProtocolDefinitionError(
                        "Message streams cannot inject binary ports"
                    )
                namespace.reserve_name(wire_name)
                namespace._subscriptions.append(message_stream)
                return function
            if gates:
                raise ProtocolDefinitionError(
                    "Declare binary stream gates on @router.stream"
                )
            if raises:
                raise ProtocolDefinitionError(
                    "Binary stream errors use endpoint rejections, not raises"
                )
            definition = stream_definition(
                name=wire_name,
                function=function,
                content_type=content_type or "application/octet-stream",
                input_content_type=input_content_type,
                summary=summary or _docstring_summary(function),
                resolver_scope=namespace.resolver_scope,
            )
            namespace.reserve_name(wire_name)
            namespace._streams.append(definition)
            function.__dict__["__canon_stream__"] = namespace, local
            return function

        return decorate

    def namespace(
        self,
        name: str,
        /,
        *,
        raises: Iterable[RpcErrorDeclaration] = (),
        resolver_scope: RpcResolverScope | None = None,
        connection: _Connection = "shared",
    ) -> WebSocketNamespace:
        self.ensure_mutable()
        local = _name(name, "child namespace name")
        child = WebSocketNamespace(
            join_rpc_name(self.name, local),
            resolver_scope=resolver_scope
            if resolver_scope is not None
            else self.resolver_scope,
            connection=connection,
        )
        child.error_registry = self.error_registry
        child._raises = self.raises
        child._raises = child.merge_raises(
            raises, owner=f"WebSocket namespace {child.name}"
        )
        self._children.append(child)
        return child

    def include_namespace(self, namespace: WebSocketNamespace) -> None:
        self.ensure_mutable()
        if not isinstance(namespace, WebSocketNamespace):
            raise ProtocolDefinitionError(
                "include_namespace expects a WebSocketNamespace"
            )
        if namespace is self:
            raise ProtocolDefinitionError("A namespace cannot include itself")
        snapshot = namespace.snapshot(join_rpc_name(self.name, namespace.name))
        names = _namespace_names(self)
        included = _namespace_names(snapshot)
        duplicates = names.intersection(included)
        if duplicates:
            raise ProtocolDefinitionError(
                f"Duplicate RPC route: {', '.join(sorted(duplicates))}"
            )
        combined = names | included
        for name in combined:
            segments = name.split(".")
            if any(".".join(segments[:i]) in combined for i in range(1, len(segments))):
                raise ProtocolDefinitionError(
                    f"RPC name {name!r} conflicts with an operation namespace"
                )
        controls = _namespace_controls(self) | _namespace_controls(snapshot)
        if overlap := controls.intersection(combined):
            raise ProtocolDefinitionError(
                f"RPC stream control collides with an operation: {sorted(overlap)[0]}"
            )
        self._children.append(snapshot)

    def freeze(self) -> RpcProtocol:
        if self._protocol is None:
            definitions = [
                method_definition(
                    name=r.name,
                    function=r.function,
                    handler_name=r.function.__name__,
                    summary=r.summary,
                    raises=r.raises,
                    gates=r.gates,
                    server=None,
                    resolver_scope=r.resolver_scope,
                    timeout_seconds=r.timeout_seconds,
                    has_timeout=r.has_timeout,
                    idempotent=r.idempotent,
                    params_name=r.params_name or r.name,
                )
                for r in self.routes
            ]
            subscriptions = list(self.subscriptions)
            streams = list(self.streams)
            sockets = list(self.sockets)
            for child in self.children:
                protocol = child.freeze()
                definitions.extend(protocol.methods)
                subscriptions.extend(protocol.subscriptions)
                streams.extend(protocol.streams)
                sockets.extend(protocol.sockets)
            duplicate_requests = {
                name
                for name, count in Counter(d.request_name for d in definitions).items()
                if count > 1
            }
            definitions = [
                replace(
                    d,
                    request_name=request_name(d.name)
                    if d.request_name in duplicate_requests
                    else d.request_name,
                )
                for d in definitions
            ]
            if self.connection == "dedicated":
                session = self.name
                definitions = [replace(d, session=session) for d in definitions]
                subscriptions = [replace(s, session=session) for s in subscriptions]
            self._protocol = RpcProtocol(
                methods=definitions,
                subscriptions=subscriptions,
                streams=streams,
                sockets=sockets,
            )
        return self._protocol

    def create_server(
        self,
        *,
        context: object | Mapping[type[Any], object] | None = None,
        resolver: RpcResolverLike | None = None,
        error_mapper: RpcErrorMapper | None = None,
        limits: Limits | None = None,
        middleware: Sequence[RpcMiddlewareLike] = (),
    ) -> RpcServer:
        return RpcServer.from_protocol(
            self.protocol,
            resolver=resolver_with_context(resolver, context),
            error_mapper=error_mapper,
            limits=limits,
            middleware=middleware,
        )

    def merge_raises(
        self, raises: Iterable[RpcErrorDeclaration], *, owner: str
    ) -> tuple[type[RpcError], ...]:
        declarations = tuple(raises)
        canonical = tuple(error for error in declarations if isinstance(error, Error))
        registry = self.error_registry
        if canonical:
            registry = ErrorRegistry.merge(
                *((registry,) if registry is not None else ()),
                ErrorRegistry(errors=canonical),
                type_base=registry.type_base if registry is not None else None,
            )
        result = merge_error_declarations(
            self.raises, declarations, owner=owner, registry=registry
        )
        self.error_registry = registry
        return result

    def reserve_name(self, name: str) -> None:
        included_controls: set[str] = set()
        for child in self.children:
            included_controls |= _namespace_controls(child)
        if name in _namespace_names(self) or name in included_controls:
            raise ProtocolDefinitionError(f"Duplicate RPC route: {name}")
        self._names.add(name)

    def snapshot(self, namespace: str) -> WebSocketNamespace:
        snapshot = WebSocketNamespace(
            namespace,
            resolver_scope=self.resolver_scope,
            connection=self.connection,
        )
        snapshot.error_registry = self.error_registry
        snapshot._raises = self.raises

        def rename(name: str) -> str:
            local = name[len(self.name) + 1 :] if self.name else name
            return join_rpc_name(namespace, local)

        snapshot._routes = [
            replace(route, name=rename(route.name)) for route in self.routes
        ]
        snapshot._subscriptions = [
            replace(stream, name=rename(stream.name)) for stream in self.subscriptions
        ]
        snapshot._streams = [
            replace(stream, name=rename(stream.name)) for stream in self.streams
        ]
        snapshot._sockets = [
            replace(socket, name=rename(socket.name)) for socket in self.sockets
        ]
        snapshot._names = {rename(name) for name in self._names}
        snapshot._children = [
            child.snapshot(rename(child.name)) for child in self.children
        ]
        return snapshot

    def validate_function(self, function: Any, kind: str, *, coroutine: bool) -> None:
        if not isinstance(function, FunctionType) or not _is_free_function(function):
            raise ProtocolDefinitionError(
                f"RPC {kind} must decorate a free function, got {function!r}"
            )
        if coroutine and not inspect.iscoroutinefunction(function):
            raise ProtocolDefinitionError(
                f"RPC method {function.__qualname__} must be async"
            )

    def ensure_mutable(self) -> None:
        if self._protocol is not None:
            raise ProtocolDefinitionError(
                f"WebSocketNamespace {self.name!r} is frozen because its protocol was "
                "already materialized (directly or by RpcDefinition)"
            )


class _SocketOptions(TypedDict, total=False):
    raises: Iterable[RpcErrorDeclaration]
    resolver_scope: RpcResolverScope
    connection: _Connection
    version: int
    context: Callable[..., Awaitable[Any]] | None
    rejects: Sequence[RpcRejectionDeclaration]
    rejections: RpcRejections | None
    middleware: Sequence[RpcMiddlewareLike]
    limits: Limits | None
    drain: RpcDrain | None
    dependencies: Sequence[Depends]
    requires: Requirements


class WebSocket:
    def __init__(
        self,
        path: str,
        *,
        default_namespace: str = "",
        name: str | None = None,
        summary: str | None = None,
        subprotocol: str | None = None,
        namespaces: Sequence[WebSocketNamespace] = (),
        **options: Unpack[_SocketOptions],
    ) -> None:
        _validate_socket(path, options)
        connection = options.get("connection", "shared")
        root = WebSocketNamespace(
            raises=options.get("raises", ()),
            resolver_scope=options.get("resolver_scope", call_scope),
            connection=connection if default_namespace == "" else "shared",
        )
        direct = (
            root
            if default_namespace == ""
            else root.namespace(default_namespace, connection=connection)
        )
        self._namespaces = _socket_namespaces(root, namespaces)
        self._path = path
        self.name = name
        self.summary = summary
        self.subprotocol = subprotocol
        self.requires = options.get("requires", ())
        self.dependencies = tuple(options.get("dependencies", ()))
        self.version = options.get("version", 1)
        self.context = options.get("context")
        self.rejects = tuple(options.get("rejects", ()))
        self.rejections = options.get("rejections")
        self.middleware = tuple(options.get("middleware", ()))
        self.limits = options.get("limits")
        self.drain = options.get("drain")
        self.method = direct.method
        self.stream = direct.stream

    def namespace(
        self,
        name: str,
        /,
        *,
        raises: Iterable[RpcErrorDeclaration] = (),
        resolver_scope: RpcResolverScope | None = None,
        connection: _Connection = "shared",
    ) -> WebSocketNamespace:
        return self._namespaces[0].namespace(
            name, raises=raises, resolver_scope=resolver_scope, connection=connection
        )

    @property
    def path(self) -> str:
        return self._path

    @property
    def namespaces(self) -> tuple[WebSocketNamespace, ...]:
        return self._namespaces


def endpoint_path_variables(path: str) -> tuple[str, ...]:
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or (path != "/" and path.endswith("/"))
        or any(token in path for token in ("?", "#", "//"))
    ):
        raise ProtocolDefinitionError(f"Invalid RPC endpoint path: {path!r}")
    variables = tuple(re.findall(r"{([^{}]+)}", path))
    literal = re.sub(r"{[^{}]+}", "", path)
    if (
        len(variables) != len(set(variables))
        or any(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", v) is None for v in variables)
        or "{" in literal
        or "}" in literal
    ):
        raise ProtocolDefinitionError(f"Invalid RPC path variables: {path!r}")
    return variables


def declare_socket(
    namespace: WebSocketNamespace,
    function: Any,
    *,
    name: str | None = None,
    protocol: SocketProtocol | None = None,
    messages: Iterable[MessageType] | None = None,
    closes: Iterable[RpcRejectionDeclaration] = (),
    summary: str | None = None,
) -> None:
    namespace.ensure_mutable()
    if protocol is not None and not isinstance(protocol, SocketProtocol):
        raise ProtocolDefinitionError("RPC socket protocol must be a SocketProtocol")
    if messages is None:
        messages = tuple(MessageType)
    try:
        declared = frozenset(MessageType(item) for item in messages)
    except ValueError as error:
        raise ProtocolDefinitionError(
            "RPC socket messages must be MessageType values"
        ) from error
    if not declared:
        raise ProtocolDefinitionError("RPC socket needs at least one message type")
    message_types = tuple(item for item in MessageType if item in declared)
    namespace.validate_function(function, "socket", coroutine=False)
    local = _name(name if name is not None else function.__name__, "socket name")
    wire_name = join_rpc_name(namespace.name, local)
    definition = socket_definition(
        name=wire_name,
        function=function,
        messages=message_types,
        protocol=protocol,
        closes=rejecting_contracts(closes, f"RPC socket {wire_name}"),
        summary=summary if summary is not None else _docstring_summary(function),
        resolver_scope=namespace.resolver_scope,
    )
    namespace.reserve_name(wire_name)
    namespace._sockets.append(definition)
    function.__dict__["__canon_socket__"] = namespace, local


def join_rpc_name(*parts: str) -> str:
    return ".".join(part for part in parts if part)


def normalize_namespace(value: object) -> str:
    namespace = str(value)
    if namespace:
        _name(namespace, "namespace")
    return namespace


def request_name(wire_name: str) -> str:
    return "".join(part.capitalize() for part in wire_name.split(".")) + "Request"


def _validate_socket(path: str, options: _SocketOptions) -> None:
    if path != "":
        endpoint_path_variables(path)
    unknown = options.keys() - _SocketOptions.__optional_keys__
    if unknown:
        raise TypeError(f"Unexpected WebSocket option {min(unknown)!r}")


def _socket_namespaces(
    root: WebSocketNamespace, namespaces: Sequence[WebSocketNamespace]
) -> tuple[WebSocketNamespace, ...]:
    groups = tuple(namespaces)
    if any(not isinstance(namespace, WebSocketNamespace) for namespace in groups):
        raise ProtocolDefinitionError(
            "namespaces must contain WebSocketNamespace objects"
        )
    return (root, *groups)


def _validate_timeout(timeout_seconds: object) -> None:
    if (
        not isinstance(timeout_seconds, (int, float))
        or isinstance(timeout_seconds, bool)
        or not isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ProtocolDefinitionError(
            "Method timeout must be finite and positive or None"
        )


def _name(value: object, kind: str) -> str:
    if not isinstance(value, str) or any(
        re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", segment) is None
        for segment in value.split(".")
    ):
        raise ProtocolDefinitionError(f"Invalid RPC {kind}: {value!r}")
    return value


def _namespace_names(namespace: WebSocketNamespace) -> set[str]:
    names = set(namespace._names)
    for child in namespace.children:
        names |= _namespace_names(child)
    return names


def _namespace_controls(namespace: WebSocketNamespace) -> set[str]:
    controls = {
        f"{stream.name}.{suffix}"
        for stream in namespace.subscriptions
        for suffix in ("open", "cancel")
    }
    for child in namespace.children:
        controls |= _namespace_controls(child)
    return controls


def _is_free_function(function: FunctionType) -> bool:
    return "." not in function.__qualname__.rsplit("<locals>.", 1)[-1]


def _docstring_summary(function: Any) -> str | None:
    doc = inspect.getdoc(function)
    return None if not doc else doc.splitlines()[0].strip() or None
