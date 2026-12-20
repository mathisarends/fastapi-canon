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

# smelt: ignore-next[architecture/import-cycle] -- types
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
class RpcChannelMethod:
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


class WebSocketChannel:
    def __init__(
        self,
        *,
        namespace: str = "",
        raises: Iterable[RpcErrorDeclaration] = (),
        resolver_scope: RpcResolverScope = call_scope,
        connection: _Connection = "shared",
    ) -> None:
        if not isinstance(namespace, str):
            raise ProtocolDefinitionError("RPC namespace must be a string")
        if connection not in ("shared", "dedicated"):
            raise ProtocolDefinitionError(
                'RPC channel connection must be "shared" or "dedicated"'
            )
        self._namespace = normalize_namespace(namespace)
        if connection == "dedicated" and not self._namespace:
            raise ProtocolDefinitionError("A dedicated RPC channel needs a namespace")
        self._connection = connection
        self._name = self._namespace or "channel"
        self.error_registry: ErrorRegistry | None = None
        self._raises: tuple[type[RpcError], ...] = ()
        self._raises = self.merge_raises(raises, owner=f"RPC channel {self.name}")
        if not callable(resolver_scope):
            raise ProtocolDefinitionError("RPC resolver scope must be callable")
        self._resolver_scope = resolver_scope
        self._routes: list[RpcChannelMethod] = []
        self._subscriptions: list[RpcSubscriptionDefinition] = []
        self._streams: list[RpcStreamDefinition] = []
        self._sockets: list[RpcSocketDefinition] = []
        self._children: list[WebSocketChannel] = []
        self._names: set[str] = set()
        self._protocol: RpcProtocol | None = None

    @property
    def name(self) -> str:
        return self._name

    @property
    def namespace(self) -> str:
        return self._namespace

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
    def routes(self) -> tuple[RpcChannelMethod, ...]:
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
    def children(self) -> tuple[WebSocketChannel, ...]:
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
        channel = self
        channel.ensure_mutable()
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
            channel.validate_function(function, "method", coroutine=True)
            wire_name = join_rpc_name(
                channel.namespace, local_name or function.__name__
            )
            merged_raises = channel.merge_raises(
                raises,
                owner=f"RPC method {wire_name}",
            )
            channel.reserve_name(wire_name)
            channel._routes.append(
                RpcChannelMethod(
                    wire_name,
                    function,
                    summary or _docstring_summary(function),
                    merged_raises,
                    channel.resolver_scope,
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
        channel = self
        channel.ensure_mutable()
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
            channel.validate_function(function, "stream", coroutine=False)
            local = _name(name or function.__name__, "stream name")
            wire_name = join_rpc_name(channel.namespace, local)
            if (
                inspect.isasyncgenfunction(function)
                and stream_payload(function) is not bytes
            ):
                if content_type is not None or input_content_type is not None:
                    raise ProtocolDefinitionError(
                        "Content types apply only to binary streams"
                    )
                merged_raises = channel.merge_raises(
                    raises,
                    owner=f"RPC stream {wire_name}",
                )
                message_stream = subscription_definition(
                    name=wire_name,
                    function=function,
                    summary=summary or _docstring_summary(function),
                    resolver_scope=channel.resolver_scope,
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
                channel.reserve_name(wire_name)
                channel._subscriptions.append(message_stream)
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
                resolver_scope=channel.resolver_scope,
            )
            channel.reserve_name(wire_name)
            channel._streams.append(definition)
            function.__dict__["__rpckit_stream__"] = channel, local
            return function

        return decorate

    def child(
        self,
        name: str,
        /,
        *,
        raises: Iterable[RpcErrorDeclaration] = (),
        resolver_scope: RpcResolverScope | None = None,
        connection: _Connection = "shared",
    ) -> WebSocketChannel:
        self.ensure_mutable()
        local = _name(name, "child channel name")
        child = WebSocketChannel(
            namespace=join_rpc_name(self.namespace, local),
            resolver_scope=resolver_scope
            if resolver_scope is not None
            else self.resolver_scope,
            connection=connection,
        )
        child._name = join_rpc_name(self.name, local)
        child.error_registry = self.error_registry
        child._raises = self.raises
        child._raises = child.merge_raises(raises, owner=f"RPC channel {child.name}")
        self._children.append(child)
        return child

    def include_channel(self, channel: WebSocketChannel) -> None:
        self.ensure_mutable()
        if not isinstance(channel, WebSocketChannel):
            raise ProtocolDefinitionError("include_channel expects a WebSocketChannel")
        if channel is self:
            raise ProtocolDefinitionError("A channel cannot include itself")
        snapshot = channel.snapshot(join_rpc_name(self.namespace, channel.namespace))
        names = _channel_names(self)
        included = _channel_names(snapshot)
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
        controls = _channel_controls(self) | _channel_controls(snapshot)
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
                session = self.namespace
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
        return RpcServer.from_channel(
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
            included_controls |= _channel_controls(child)
        if name in _channel_names(self) or name in included_controls:
            raise ProtocolDefinitionError(f"Duplicate RPC route: {name}")
        self._names.add(name)

    def snapshot(self, namespace: str) -> WebSocketChannel:
        snapshot = WebSocketChannel(
            namespace=namespace,
            resolver_scope=self.resolver_scope,
            connection=self.connection,
        )
        snapshot._name = self.name
        snapshot.error_registry = self.error_registry
        snapshot._raises = self.raises

        def rename(name: str) -> str:
            local = name[len(self.namespace) + 1 :] if self.namespace else name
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
            child.snapshot(rename(child.namespace)) for child in self.children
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
                f"WebSocketChannel {self.name!r} is frozen because its protocol was "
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
        channels: Sequence[WebSocketChannel] = (),
        **options: Unpack[_SocketOptions],
    ) -> None:
        _validate_socket(path, options)
        connection = options.get("connection", "shared")
        root = WebSocketChannel(
            raises=options.get("raises", ()),
            resolver_scope=options.get("resolver_scope", call_scope),
            connection=connection if default_namespace == "" else "shared",
        )
        direct = (
            root
            if default_namespace == ""
            else root.child(default_namespace, connection=connection)
        )
        self._channels = _socket_channels(root, channels)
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
    ) -> WebSocketChannel:
        return self._channels[0].child(
            name, raises=raises, resolver_scope=resolver_scope, connection=connection
        )

    @property
    def path(self) -> str:
        return self._path

    @property
    def channels(self) -> tuple[WebSocketChannel, ...]:
        return self._channels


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
    channel: WebSocketChannel,
    function: Any,
    *,
    name: str | None = None,
    protocol: SocketProtocol | None = None,
    messages: Iterable[MessageType] | None = None,
    closes: Iterable[RpcRejectionDeclaration] = (),
    summary: str | None = None,
) -> None:
    channel.ensure_mutable()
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
    channel.validate_function(function, "socket", coroutine=False)
    local = _name(name if name is not None else function.__name__, "socket name")
    wire_name = join_rpc_name(channel.namespace, local)
    definition = socket_definition(
        name=wire_name,
        function=function,
        messages=message_types,
        protocol=protocol,
        closes=rejecting_contracts(closes, f"RPC socket {wire_name}"),
        summary=summary if summary is not None else _docstring_summary(function),
        resolver_scope=channel.resolver_scope,
    )
    channel.reserve_name(wire_name)
    channel._sockets.append(definition)
    function.__dict__["__rpckit_socket__"] = channel, local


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


def _socket_channels(
    root: WebSocketChannel, channels: Sequence[WebSocketChannel]
) -> tuple[WebSocketChannel, ...]:
    groups = tuple(channels)
    if any(not isinstance(channel, WebSocketChannel) for channel in groups):
        raise ProtocolDefinitionError(
            "WebSocket channels must be WebSocketChannel objects"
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


def _channel_names(channel: WebSocketChannel) -> set[str]:
    names = set(channel._names)
    for child in channel.children:
        names |= _channel_names(child)
    return names


def _channel_controls(channel: WebSocketChannel) -> set[str]:
    controls = {
        f"{stream.name}.{suffix}"
        for stream in channel.subscriptions
        for suffix in ("open", "cancel")
    }
    for child in channel.children:
        controls |= _channel_controls(child)
    return controls


def _is_free_function(function: FunctionType) -> bool:
    return "." not in function.__qualname__.rsplit("<locals>.", 1)[-1]


def _docstring_summary(function: Any) -> str | None:
    doc = inspect.getdoc(function)
    return None if not doc else doc.splitlines()[0].strip() or None
