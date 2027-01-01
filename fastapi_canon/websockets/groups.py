from __future__ import annotations

import inspect
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from types import FunctionType
from typing import Any, Unpack

from fastapi_canon.error import ErrorDeclaration
from fastapi_canon.error.registry import AnyError, ErrorRegistry
from fastapi_canon.routing import (
    GateStep,
    Requirements,
    access_steps,
    gate_errors,
    gate_steps,
    is_public,
    normalize_raises,
)
from fastapi_canon.validation import (
    is_operation_name,
    is_positive_number,
    operation_name_error,
)

from .errors import ProtocolDefinitionError
from .options import (
    SocketDeclaration,
)
from .protocol import (
    ServiceProtocol,
    SocketDefinition,
    StreamDefinition,
    SubscriptionDefinition,
    method_definition,
    socket_definition,
    stream_definition,
    stream_payload,
    subscription_definition,
)
from .sockets import SocketProtocol
from .streams import (
    BinaryInput,
    BinaryOutput,
)


class _TimeoutDefault(Enum):
    INHERIT = "inherit"


_INHERIT_TIMEOUT = _TimeoutDefault.INHERIT


@dataclass(frozen=True, slots=True)
class WebSocketMethod:
    name: str
    function: FunctionType
    summary: str | None
    raises: tuple[AnyError, ...]
    timeout_seconds: float | None = None
    _has_timeout: bool = False
    idempotent: bool = False
    params_name: str = ""
    gates: tuple[GateStep, ...] = ()
    connection_variables: tuple[str, ...] = ()
    public: bool = False

    @property
    def has_timeout(self) -> bool:
        return self._has_timeout


class OperationGroup:
    def __init__(
        self,
        name: str = "",
        *,
        raises: Sequence[ErrorDeclaration] = (),
        session: bool = False,
    ) -> None:
        self._name = _namespace_name(name, session=session)
        self._session = session
        self.error_registry: ErrorRegistry | None = None
        self._raises: tuple[AnyError, ...] = ()
        self._raises = self.merge_raises(raises)
        self._routes: list[WebSocketMethod] = []
        self._streams: list[SubscriptionDefinition] = []
        self._binary_streams: list[StreamDefinition] = []
        self._sockets: list[SocketDefinition] = []
        self._children: list[OperationGroup] = []
        self._names: set[str] = set()
        self._protocol: ServiceProtocol | None = None

    @property
    def name(self) -> str:
        return self._name

    @property
    def session(self) -> bool:
        return self._session

    @property
    def raises(self) -> tuple[AnyError, ...]:
        return self._raises

    @property
    def routes(self) -> tuple[WebSocketMethod, ...]:
        return tuple(self._routes)

    @property
    def streams(self) -> tuple[SubscriptionDefinition, ...]:
        return tuple(self._streams)

    @property
    def sockets(self) -> tuple[SocketDefinition, ...]:
        return tuple(self._sockets)

    @property
    def children(self) -> tuple[OperationGroup, ...]:
        return tuple(self._children)

    @property
    def protocol(self) -> ServiceProtocol:
        return self.freeze()

    def method[Handler: Callable[..., Any]](
        self,
        *,
        name: str | None = None,
        summary: str | None = None,
        raises: Sequence[ErrorDeclaration] = (),
        requires: Requirements = (),
        timeout_seconds: float | _TimeoutDefault | None = _INHERIT_TIMEOUT,
        idempotent: bool = False,
    ) -> Callable[[Handler], Handler]:
        namespace = self
        namespace.ensure_mutable()
        if type(idempotent) is not bool:
            raise ProtocolDefinitionError("Method idempotent must be a bool")
        has_timeout = timeout_seconds is not _INHERIT_TIMEOUT
        if has_timeout and timeout_seconds is not None:
            _validate_timeout(timeout_seconds)
        local_name = None if name is None else _name(name, "method name")
        own_timeout = (
            timeout_seconds if isinstance(timeout_seconds, (int, float)) else None
        )
        gates = gate_steps(requires)
        raises = (*gate_errors(gates), *normalize_raises(raises, parameter="raises"))

        def decorate(handler: Handler) -> Handler:
            function = namespace.validate_function(handler, "method", coroutine=True)
            wire_name = join_wire_name(namespace.name, local_name or function.__name__)
            merged_raises = namespace.merge_raises(raises)
            namespace.reserve_name(wire_name)
            namespace._routes.append(
                WebSocketMethod(
                    wire_name,
                    function,
                    summary or _docstring_summary(function),
                    merged_raises,
                    own_timeout,
                    has_timeout,
                    idempotent,
                    wire_name,
                    gates,
                )
            )
            return handler

        return decorate

    def stream[Handler: Callable[..., Any]](
        self,
        *,
        name: str | None = None,
        summary: str | None = None,
        raises: Sequence[ErrorDeclaration] = (),
        requires: Requirements = (),
    ) -> Callable[[Handler], Handler]:
        namespace = self
        namespace.ensure_mutable()
        local_name = None if name is None else _name(name, "stream name")
        gates = gate_steps(requires)
        raises = (*gate_errors(gates), *normalize_raises(raises, parameter="raises"))

        def decorate(handler: Handler) -> Handler:
            function = namespace.validate_function(
                handler, "message stream", coroutine=False
            )
            local = local_name or _name(function.__name__, "message stream name")
            wire_name = join_wire_name(namespace.name, local)
            if (
                not inspect.isasyncgenfunction(function)
                or stream_payload(function, "Message stream") is bytes
            ):
                raise ProtocolDefinitionError(
                    "Use @router.stream(path) for binary streams."
                )
            merged_raises = namespace.merge_raises(raises)
            message_stream = subscription_definition(
                name=wire_name,
                function=function,
                summary=summary or _docstring_summary(function),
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
            namespace._streams.append(message_stream)
            return handler

        return decorate

    def namespace(
        self,
        name: str,
        /,
        *,
        raises: Sequence[ErrorDeclaration] = (),
        session: bool = False,
    ) -> OperationGroup:
        self.ensure_mutable()
        local = _name(name, "child namespace name")
        child = OperationGroup(
            join_wire_name(self.name, local),
            session=session,
        )
        child.error_registry = self.error_registry
        child._raises = self.raises
        child._raises = child.merge_raises(raises)
        self._children.append(child)
        return child

    def freeze(self) -> ServiceProtocol:
        if self._protocol is not None:
            return self._protocol
        definitions = [
            method_definition(
                name=r.name,
                function=r.function,
                handler_name=r.function.__name__,
                summary=r.summary,
                raises=r.raises,
                gates=r.gates,
                connection_variables=r.connection_variables,
                public=r.public,
                connection=None,
                timeout_seconds=r.timeout_seconds,
                has_timeout=r.has_timeout,
                idempotent=r.idempotent,
                params_name=r.params_name or r.name,
            )
            for r in self.routes
        ]
        subscriptions = list(self.streams)
        streams = list(self._binary_streams)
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
        if self.session:
            session = self.name
            definitions = [replace(d, session=session) for d in definitions]
            subscriptions = [replace(s, session=session) for s in subscriptions]
        self._protocol = ServiceProtocol(
            methods=definitions,
            subscriptions=subscriptions,
            streams=streams,
            sockets=sockets,
        )
        return self._protocol

    def merge_raises(self, raises: Sequence[ErrorDeclaration]) -> tuple[AnyError, ...]:
        declared = normalize_raises(raises, parameter="raises")
        if declared:
            self.error_registry = ErrorRegistry.merge(
                *(() if self.error_registry is None else (self.error_registry,)),
                ErrorRegistry(errors=declared),
            )
        return tuple(dict.fromkeys((*self.raises, *declared)))

    def reserve_name(self, name: str) -> None:
        included_controls: set[str] = set()
        for child in self.children:
            included_controls |= _namespace_controls(child)
        if name in _namespace_names(self) or name in included_controls:
            raise ProtocolDefinitionError(f"Duplicate WebSocket operation: {name}")
        self._names.add(name)

    def snapshot(
        self,
        *,
        raises: Sequence[AnyError],
        gates: tuple[GateStep, ...] = (),
        connection_variables: tuple[str, ...] = (),
        default: tuple[GateStep, ...] = (),
        namespace: str = "",
    ) -> OperationGroup:
        snapshot = OperationGroup(
            join_wire_name(namespace, self.name), raises=raises, session=self.session
        )
        snapshot._raises = snapshot.merge_raises(self.raises)

        def access(
            name: str, own: Sequence[GateStep], errors: Sequence[AnyError]
        ) -> tuple[tuple[GateStep, ...], tuple[AnyError, ...]]:
            declared = (*gates, *own)
            steps = access_steps(
                declared, default, operation=f"WebSocket operation {name!r}"
            )
            inherited = () if declared else gate_errors(steps)
            return steps, snapshot.merge_raises((*inherited, *errors))

        def opened(own: Sequence[GateStep]) -> bool:
            return is_public(step.dependency for step in (*gates, *own))

        snapshot._routes = []
        for route in self.routes:
            name = join_wire_name(namespace, route.name)
            steps, errors = access(name, route.gates, route.raises)
            snapshot._routes.append(
                replace(
                    route,
                    name=name,
                    params_name=route.params_name
                    and join_wire_name(namespace, route.params_name),
                    raises=errors,
                    gates=steps,
                    connection_variables=connection_variables,
                    public=opened(route.gates),
                )
            )
        snapshot._streams = []
        for stream in self.streams:
            own = [item.step for item in stream.gates]
            name = join_wire_name(namespace, stream.name)
            steps, errors = access(name, own, stream.raises)
            snapshot._streams.append(
                subscription_definition(
                    name=name,
                    function=stream.function,
                    summary=stream.summary,
                    raises=errors,
                    gates=steps,
                    connection_variables=connection_variables,
                    public=opened(own),
                )
            )
        snapshot._binary_streams = list(self._binary_streams)
        snapshot._sockets = list(self.sockets)
        snapshot._names = {join_wire_name(namespace, name) for name in self._names}
        snapshot._children = [
            child.snapshot(
                raises=raises,
                gates=gates,
                connection_variables=connection_variables,
                namespace=namespace,
            )
            for child in self.children
        ]
        return snapshot

    def validate_function(
        self, function: Any, kind: str, *, coroutine: bool
    ) -> FunctionType:
        if not isinstance(function, FunctionType) or not _is_free_function(function):
            raise ProtocolDefinitionError(
                f"WebSocket {kind} must decorate a free function, got {function!r}"
            )
        if coroutine and not inspect.iscoroutinefunction(function):
            raise ProtocolDefinitionError(
                f"WebSocket method {function.__qualname__} must be async"
            )

        return function

    def ensure_mutable(self) -> None:
        if self._protocol is not None:
            raise ProtocolDefinitionError(
                f"WebSocket operations for {self.name!r} are frozen. "
                "Declare all operations before building the app."
            )


def combine_snapshots(
    snapshots: Sequence[OperationGroup], *, raises: Sequence[AnyError] = ()
) -> OperationGroup:
    combined = OperationGroup(raises=raises)
    names: set[str] = set()
    for snapshot in snapshots:
        included = _namespace_names(snapshot)
        if duplicates := names.intersection(included):
            raise ProtocolDefinitionError(
                f"Duplicate WebSocket operation: {', '.join(sorted(duplicates))}"
            )
        names |= included
        combined._children.append(snapshot)
    for name in names:
        segments = name.split(".")
        if any(".".join(segments[:i]) in names for i in range(1, len(segments))):
            raise ProtocolDefinitionError(
                f"WebSocket operation {name!r} conflicts with an operation namespace"
            )
    return combined


def adopt_snapshots(session: OperationGroup, members: Sequence[OperationGroup]) -> None:
    for member in members:
        if member.name != session.name and not member.name.startswith(
            f"{session.name}."
        ):
            raise ProtocolDefinitionError(
                f"WebSocket namespace {member.name!r} joins the session connection "
                f"of {session.name!r}; include its router in the session router"
            )
        session._children.append(member)


def endpoint_path_variables(path: str) -> tuple[str, ...]:
    if not _is_endpoint_path(path):
        raise ProtocolDefinitionError(f"Invalid WebSocket path: {path!r}")
    variables = tuple(re.findall(r"{([^{}]+)}", path))
    literal = re.sub(r"{[^{}]+}", "", path)
    if (
        len(variables) != len(set(variables))
        or any(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", v) is None for v in variables)
        or re.search(r"[{}]", literal) is not None
    ):
        raise ProtocolDefinitionError(f"Invalid WebSocket path variables: {path!r}")
    return variables


def binary_stream(
    namespace: OperationGroup,
    name: str | None = None,
    *,
    media_type: str | None = None,
    input_media_type: str | None = None,
    summary: str | None = None,
) -> Callable[[Any], Any]:
    namespace.ensure_mutable()
    if media_type is not None and (not isinstance(media_type, str) or not media_type):
        raise ProtocolDefinitionError("Binary stream media_type cannot be empty")
    if input_media_type is not None and (
        not isinstance(input_media_type, str) or not input_media_type
    ):
        raise ProtocolDefinitionError("Binary stream input_media_type cannot be empty")

    def decorate(function: FunctionType) -> FunctionType:
        namespace.validate_function(function, "binary stream", coroutine=False)
        local = _name(function.__name__ if name is None else name, "binary stream name")
        wire_name = join_wire_name(namespace.name, local)
        definition = stream_definition(
            name=wire_name,
            function=function,
            media_type=media_type or "application/octet-stream",
            input_media_type=input_media_type,
            summary=summary or _docstring_summary(function),
        )
        namespace.reserve_name(wire_name)
        namespace._binary_streams.append(definition)
        function.__dict__["__canon_stream__"] = namespace, definition
        return function

    return decorate


def declare_socket(
    namespace: OperationGroup,
    function: Any,
    **declaration: Unpack[SocketDeclaration],
) -> None:
    namespace.ensure_mutable()
    name = declaration.get("name")
    protocol = declaration.get("protocol")
    summary = declaration.get("summary")
    if protocol is not None and not isinstance(protocol, SocketProtocol):
        raise ProtocolDefinitionError("WebSocket protocol must be a SocketProtocol")
    namespace.validate_function(function, "socket", coroutine=False)
    local = _name(name if name is not None else function.__name__, "socket name")
    wire_name = join_wire_name(namespace.name, local)
    definition = socket_definition(
        name=wire_name,
        function=function,
        protocol=protocol,
        summary=summary if summary is not None else _docstring_summary(function),
    )
    namespace.reserve_name(wire_name)
    namespace._sockets.append(definition)
    function.__dict__["__canon_socket__"] = namespace, local


def join_wire_name(*parts: str) -> str:
    return ".".join(part for part in parts if part)


def normalize_namespace(value: object) -> str:
    namespace = str(value)
    if namespace:
        _name(namespace, "namespace")
    return namespace


def request_name(wire_name: str) -> str:
    return "".join(part.capitalize() for part in wire_name.split(".")) + "Request"


def _is_endpoint_path(path: object) -> bool:
    if path == "/":
        return True
    if not isinstance(path, str) or any(token in path for token in ("?", "#", "//")):
        return False
    return path.startswith("/") and not path.endswith("/")


def _namespace_name(name: object, *, session: bool) -> str:
    if not isinstance(name, str):
        raise ProtocolDefinitionError("WebSocket namespace must be a string")
    normalized = normalize_namespace(name)
    if session and not normalized:
        raise ProtocolDefinitionError("A session connection needs a namespace")
    return normalized


def _validate_timeout(timeout_seconds: object) -> None:
    if not is_positive_number(timeout_seconds):
        raise ProtocolDefinitionError(
            "Method timeout must be finite and positive or None"
        )


def _name(value: object, kind: str) -> str:
    if not is_operation_name(value):
        raise ProtocolDefinitionError(
            f"Invalid WebSocket {kind}: {operation_name_error(value)}"
        )
    return value


def _namespace_names(namespace: OperationGroup) -> set[str]:
    names = set(namespace._names)
    for child in namespace.children:
        names |= _namespace_names(child)
    return names


def _namespace_controls(namespace: OperationGroup) -> set[str]:
    controls: set[str] = set()
    for stream in namespace.streams:
        controls.update((f"{stream.name}.open", f"{stream.name}.cancel"))
    for child in namespace.children:
        controls |= _namespace_controls(child)
    return controls


def _is_free_function(function: FunctionType) -> bool:
    return "." not in function.__qualname__.rsplit("<locals>.", 1)[-1]


def _docstring_summary(function: Any) -> str | None:
    doc = inspect.getdoc(function)
    return None if not doc else doc.splitlines()[0].strip() or None
