from __future__ import annotations

import inspect
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from math import isfinite
from types import FunctionType
from typing import Any, Literal, overload

from fastapi_canon.error import Error, ErrorRegistry
from fastapi_canon.integrations.websockets.connection import RpcLimits
from fastapi_canon.integrations.websockets.dependencies import (
    RpcResolverLike,
    RpcResolverScope,
    call_scope,
    resolver_with_context,
)
from fastapi_canon.integrations.websockets.errors import (
    ProtocolDefinitionError,
    RpcError,
    RpcErrorDeclaration,
    RpcRejectionDeclaration,
    merge_error_declarations,
    rejecting_contracts,
)
from fastapi_canon.integrations.websockets.middleware import (  # smelt: ignore[ARC004] -- types  # noqa: E501
    # Channel factories and serving ports share forward-only service annotations.
    RpcMiddlewareLike,
)
from fastapi_canon.integrations.websockets.protocol import (
    RpcEventErrorPolicy,
    RpcEventOverflow,
    RpcNotificationDefinition,
    RpcProtocol,
    RpcSocketDefinition,
    RpcStreamDefinition,
    RpcSubscriptionDefinition,
    method_definition,
    notification_definition,
    notification_type_definitions,
    socket_definition,
    stream_definition,
    stream_payload,
    subscription_definition,
)
from fastapi_canon.integrations.websockets.server import (
    RpcErrorMapper,
    RpcServer,
)
from fastapi_canon.integrations.websockets.sockets import (
    RpcMessageType,
    RpcSocketProtocol,
)
from fastapi_canon.integrations.websockets.streams import (
    RpcBinaryInput,
    RpcBinaryOutput,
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
    # The declared name keeps generated params model names stable when included.
    params_name: str = ""

    @property
    def has_timeout(self) -> bool:
        """Whether the declaration overrides the inherited request timeout."""
        return self._has_timeout


class RpcChannel:
    """JSON-RPC methods, events and message streams under one namespace.

    Operation names are ``<namespace>.<function_name>``. Including a channel in
    another prefixes its operations with the parent's namespace.

    With ``connection="dedicated"``, clients run the channel's operations,
    including its children's, on a connection of their own per session.
    """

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
        # Collected from raises; Composition merges it into the application catalog.
        self.error_registry: ErrorRegistry | None = None
        self._raises: tuple[type[RpcError], ...] = ()
        self._raises = self.merge_raises(raises, owner=f"RPC channel {self.name}")
        if not callable(resolver_scope):
            raise ProtocolDefinitionError("RPC resolver scope must be callable")
        self._resolver_scope = resolver_scope
        self._routes: list[RpcChannelMethod] = []
        self._events: list[RpcNotificationDefinition] = []
        self._subscriptions: list[RpcSubscriptionDefinition] = []
        self._streams: list[RpcStreamDefinition] = []
        self._sockets: list[RpcSocketDefinition] = []
        self._children: list[RpcChannel] = []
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
    def events(self) -> tuple[RpcNotificationDefinition, ...]:
        return tuple(self._events)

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
    def children(self) -> tuple[RpcChannel, ...]:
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
        timeout_seconds: float | _TimeoutDefault | None = _INHERIT_TIMEOUT,
        idempotent: bool = False,
    ) -> Any:
        channel = self
        channel.ensure_mutable()
        if type(idempotent) is not bool:
            raise ProtocolDefinitionError("Method idempotent must be a bool")
        has_timeout = timeout_seconds is not _INHERIT_TIMEOUT
        if (
            has_timeout
            and timeout_seconds is not None
            and (
                not isinstance(timeout_seconds, (int, float))
                or isinstance(timeout_seconds, bool)
                or not isfinite(timeout_seconds)
                or timeout_seconds <= 0
            )
        ):
            raise ProtocolDefinitionError(
                "Method timeout must be finite and positive or None"
            )
        if isinstance(name, FunctionType):
            return self.method()(name)
        if name is not None and not isinstance(name, str):
            raise ProtocolDefinitionError(
                "RPC method decorator expects a function or name"
            )
        local_name = None if name is None else _name(name, "method name")
        raises = tuple(raises)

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
                )
            )
            return function

        return decorate

    @overload
    def event(self, function: FunctionType, /) -> FunctionType: ...

    @overload
    def event(
        self,
        name: str | None = None,
        /,
        *,
        payload: Any = None,
        summary: str | None = None,
        on_error: RpcEventErrorPolicy = RpcEventErrorPolicy.CONTINUE,
        overflow: RpcEventOverflow = RpcEventOverflow.BLOCK,
        buffer: int | None = None,
        raises: Iterable[RpcErrorDeclaration] = (),
    ) -> Callable[[FunctionType], FunctionType]: ...

    def event(
        self,
        name: str | FunctionType | None = None,
        /,
        *,
        payload: Any = None,
        summary: str | None = None,
        on_error: RpcEventErrorPolicy = RpcEventErrorPolicy.CONTINUE,
        overflow: RpcEventOverflow = RpcEventOverflow.BLOCK,
        buffer: int | None = None,
        raises: Iterable[RpcErrorDeclaration] = (),
    ) -> Any:
        channel = self
        channel.ensure_mutable()
        if not isinstance(on_error, RpcEventErrorPolicy):
            raise ProtocolDefinitionError("Use RpcEventErrorPolicy for event on_error")
        if not isinstance(overflow, RpcEventOverflow):
            raise ProtocolDefinitionError("Use RpcEventOverflow for event overflow")
        if buffer is not None and (type(buffer) is not int or buffer < 1):
            raise ProtocolDefinitionError("RPC event buffer must be a positive integer")
        if overflow is RpcEventOverflow.LATEST and buffer not in (None, 1):
            raise ProtocolDefinitionError("RPC event latest buffer must be 1")
        if name is not None and not isinstance(name, (str, FunctionType)):
            raise ProtocolDefinitionError(
                "RPC event decorator expects a function or name"
            )
        event_name = name if isinstance(name, str) else None
        raises = tuple(raises)

        def decorate(function: FunctionType) -> FunctionType:
            channel.validate_function(function, "event", coroutine=False)
            wire_name = join_rpc_name(
                channel.namespace, _name(event_name or function.__name__, "event name")
            )
            merged_raises = channel.merge_raises(
                raises,
                owner=f"RPC event {wire_name}",
            )
            definition = notification_definition(
                name=wire_name,
                payload=payload,
                function=function,
                summary=summary or _docstring_summary(function),
                server=None,
                on_error=on_error,
                overflow=overflow,
                buffer=buffer,
                raises=merged_raises,
            )
            channel.reserve_name(wire_name)
            channel._events.append(definition)
            return function

        return decorate(name) if isinstance(name, FunctionType) else decorate

    @overload
    def stream(self, function: FunctionType, /) -> FunctionType: ...

    @overload
    def stream(
        self,
        name: str | None = None,
        /,
        *,
        content_type: str | None = None,
        input_content_type: str | None = None,
        summary: str | None = None,
        raises: Iterable[RpcErrorDeclaration] = (),
    ) -> Callable[[FunctionType], FunctionType]: ...

    def stream(
        self,
        name: str | FunctionType | None = None,
        /,
        *,
        content_type: str | None = None,
        input_content_type: str | None = None,
        summary: str | None = None,
        raises: Iterable[RpcErrorDeclaration] = (),
    ) -> Any:
        channel = self
        channel.ensure_mutable()
        if isinstance(name, FunctionType):
            return self.stream()(name)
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

        raises = tuple(raises)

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
                )
                if any(
                    item.dependency in (RpcBinaryInput, RpcBinaryOutput)
                    for item in message_stream.injected_parameters
                ):
                    raise ProtocolDefinitionError(
                        "Message streams cannot inject binary ports"
                    )
                channel.reserve_name(wire_name)
                channel._subscriptions.append(message_stream)
                return function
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
    ) -> RpcChannel:
        self.ensure_mutable()
        local = _name(name, "child channel name")
        child = RpcChannel(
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

    def include_channel(self, channel: RpcChannel) -> None:
        """Include an independent snapshot under this channel's namespace.

        The included channel keeps its own namespace, prefixed with this one.
        Handler functions, error mappings and scopes are kept. Later
        registrations on the original channel do not change this snapshot.
        """
        self.ensure_mutable()
        if not isinstance(channel, RpcChannel):
            raise ProtocolDefinitionError("include_channel expects an RpcChannel")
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
                    server=None,
                    resolver_scope=r.resolver_scope,
                    timeout_seconds=r.timeout_seconds,
                    has_timeout=r.has_timeout,
                    idempotent=r.idempotent,
                    params_name=r.params_name or r.name,
                )
                for r in self.routes
            ]
            notifications = list(self.events)
            subscriptions = list(self.subscriptions)
            notification_types = [
                item
                for event in self.events
                for item in notification_type_definitions(event.payload)
            ]
            streams = list(self.streams)
            sockets = list(self.sockets)
            for child in self.children:
                protocol = child.freeze()
                definitions.extend(protocol.methods)
                notifications.extend(protocol.notifications)
                subscriptions.extend(protocol.subscriptions)
                notification_types.extend(protocol.notification_types)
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
                # A dedicated channel's session also carries its children.
                session = self.namespace
                definitions = [replace(d, session=session) for d in definitions]
                notifications = [replace(n, session=session) for n in notifications]
                subscriptions = [replace(s, session=session) for s in subscriptions]
            self._protocol = RpcProtocol(
                methods=definitions,
                notifications=notifications,
                subscriptions=subscriptions,
                notification_types=notification_types,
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
        limits: RpcLimits | None = None,
        strict_errors: bool = False,
        middleware: Sequence[RpcMiddlewareLike] = (),
    ) -> RpcServer:
        return RpcServer.from_channel(
            self.protocol,
            resolver=resolver_with_context(resolver, context),
            error_mapper=error_mapper,
            limits=limits,
            strict_errors=strict_errors,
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
        included_controls = set().union(
            *(_channel_controls(child) for child in self.children)
        )
        if name in _channel_names(self) or name in included_controls:
            raise ProtocolDefinitionError(f"Duplicate RPC route: {name}")
        self._names.add(name)

    def snapshot(self, namespace: str) -> RpcChannel:
        snapshot = RpcChannel(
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
        snapshot._events = [
            replace(event, name=rename(event.name)) for event in self.events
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
                f"RpcChannel {self.name!r} is frozen because its protocol was "
                "already materialized (directly or by RpcDefinition)"
            )


def declare_socket(
    channel: RpcChannel,
    function: Any,
    *,
    name: str | None = None,
    protocol: RpcSocketProtocol | None = None,
    messages: Iterable[RpcMessageType] = (RpcMessageType.TEXT, RpcMessageType.BINARY),
    closes: Iterable[RpcRejectionDeclaration] = (),
    summary: str | None = None,
) -> None:
    """Declare ``function`` as a socket of ``channel`` for one WebSocket endpoint.

    A message handler receives its first non-injected parameter as validated
    JSON and returns one response per message. Inject ``RpcSocket`` instead
    to manage the connection. ``RpcSocket[Incoming, Outgoing]`` infers JSON
    validation from its type arguments; bare ``RpcSocket`` forwards text and
    binary frames unchanged.
    """
    channel.ensure_mutable()
    if protocol is not None and not isinstance(protocol, RpcSocketProtocol):
        raise ProtocolDefinitionError(
            "RPC socket protocol must be an RpcSocketProtocol"
        )
    try:
        declared = frozenset(RpcMessageType(item) for item in messages)
    except ValueError as error:
        raise ProtocolDefinitionError(
            "RPC socket messages must be RpcMessageType values"
        ) from error
    if not declared:
        raise ProtocolDefinitionError("RPC socket needs at least one message type")
    message_types = tuple(item for item in RpcMessageType if item in declared)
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


def _name(value: object, kind: str) -> str:
    """Validate a name relative to a namespace; dots separate its segments."""
    if not isinstance(value, str) or any(
        re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", segment) is None
        for segment in value.split(".")
    ):
        raise ProtocolDefinitionError(f"Invalid RPC {kind}: {value!r}")
    return value


def _channel_names(channel: RpcChannel) -> set[str]:
    return channel._names.union(*(_channel_names(child) for child in channel.children))


def _channel_controls(channel: RpcChannel) -> set[str]:
    return {
        f"{stream.name}.{suffix}"
        for stream in channel.subscriptions
        for suffix in ("open", "cancel")
    }.union(*(_channel_controls(child) for child in channel.children))


def _is_free_function(function: FunctionType) -> bool:
    return "." not in function.__qualname__.rsplit("<locals>.", 1)[-1]


def _docstring_summary(function: Any) -> str | None:
    doc = inspect.getdoc(function)
    return None if not doc else doc.splitlines()[0].strip() or None
