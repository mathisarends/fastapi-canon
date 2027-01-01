from __future__ import annotations

import inspect
from collections import Counter
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterable
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from itertools import chain, product
from types import FunctionType, UnionType
from typing import (
    Annotated,
    Any,
    NamedTuple,
    TypeAliasType,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

from fastapi import Path
from pydantic import (
    BaseModel,
    ConfigDict,
    PydanticSchemaGenerationError,
    TypeAdapter,
    create_model,
)

from fastapi_canon.error.contracts import DEFAULT_TYPE_BASE
from fastapi_canon.error.registry import AnyError, ErrorRegistry
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing import (
    GateStep,
    Resumable,
    Resume,
    operation_inputs,
    resume_parameter,
)

from .access import CallGate, call_gates
from .dependencies import (
    InjectedParameter,
    injected_parameter,
    uses_depends,
)
from .errors import (
    MethodNotFoundError,
    ProtocolDefinitionError,
)
from .path_params import (
    WebSocketPathParams,
    is_model_type,
    is_path_parameter,
    pascal_case,
    path_params_model,
    resolve_alias,
)
from .socket_messages import SocketMessages
from .sockets import (
    BinarySocket,
    MessageType,
    Socket,
    SocketProtocol,
    TextSocket,
)
from .streams import (
    BinaryInput,
    BinaryOutput,
    StreamDirection,
)


@dataclass(frozen=True, slots=True)
class MethodDefinition:
    name: str
    handler_name: str
    request_name: str
    params: type[BaseModel] | None
    result: Any
    summary: str | None = None
    raises: tuple[AnyError, ...] = ()
    connection: str | None = None
    function: FunctionType | None = None
    injected_parameters: tuple[InjectedParameter, ...] = ()
    params_parameter: str | None = None
    params_origin: type[BaseModel] | None = None
    timeout_seconds: float | None = None
    _has_timeout: bool = False
    idempotent: bool = False
    params_fields: tuple[str, ...] = ()
    path_parameters: tuple[str, ...] = ()
    path_model: type[BaseModel] | None = None
    params_default: Callable[[], Any] | None = None
    session: str | None = None
    gates: tuple[CallGate, ...] = ()
    gate_fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.idempotent) is not bool:
            raise ProtocolDefinitionError("Method idempotent must be a bool")

    @property
    def has_timeout(self) -> bool:
        return self._has_timeout


@dataclass(frozen=True, slots=True)
class SubscriptionDefinition:
    name: str
    params: type[BaseModel] | None
    payload: Any
    function: FunctionType
    injected_parameters: tuple[InjectedParameter, ...]
    params_parameter: str | None
    params_origin: type[BaseModel] | None
    summary: str | None = None
    connection: str | None = None
    raises: tuple[AnyError, ...] = ()
    params_fields: tuple[str, ...] = ()
    path_parameters: tuple[str, ...] = ()
    path_model: type[BaseModel] | None = None
    params_default: Callable[[], Any] | None = None
    session: str | None = None
    gates: tuple[CallGate, ...] = ()
    gate_fields: tuple[str, ...] = ()
    resume_parameter: str | None = None


@dataclass(frozen=True, slots=True)
class StreamDefinition:
    name: str
    function: FunctionType
    media_type: str
    summary: str | None
    injected_parameters: tuple[InjectedParameter, ...]
    connection: str | None = None
    direction: StreamDirection = StreamDirection.SERVER_TO_CLIENT
    input_media_type: str | None = None
    path_parameters: tuple[str, ...] = ()
    path_model: type[BaseModel] | None = None

    @property
    def has_input(self) -> bool:
        return self.direction is not StreamDirection.SERVER_TO_CLIENT

    @property
    def is_generator(self) -> bool:
        return inspect.isasyncgenfunction(self.function)


@dataclass(frozen=True, slots=True)
class SocketDefinition:
    name: str
    function: FunctionType
    messages: tuple[MessageType, ...]
    summary: str | None
    injected_parameters: tuple[InjectedParameter, ...]
    connection: str | None = None
    path_parameters: tuple[str, ...] = ()
    path_model: type[BaseModel] | None = None
    protocol: SocketProtocol | None = None
    message_contract: SocketMessages | None = None
    message_parameter: str | None = None
    socket_type: type[Socket[Any, Any]] = Socket


class ServiceProtocol:
    def __init__(
        self,
        *,
        methods: Iterable[MethodDefinition] = (),
        subscriptions: Iterable[SubscriptionDefinition] = (),
        streams: Iterable[StreamDefinition] = (),
        sockets: Iterable[SocketDefinition] = (),
        version: int = 1,
    ) -> None:
        self._version = version
        self._methods = _unique("method", methods)
        self._subscriptions = _unique("message stream", subscriptions)
        self._streams = _unique("binary stream", streams)
        self._sockets = _unique("socket", sockets)
        self._check_stream_controls()
        self._error_registry = ErrorRegistry(
            errors=self._declared_errors(), type_base=DEFAULT_TYPE_BASE
        )

    @property
    def version(self) -> int:
        return self._version

    @property
    def methods(self) -> tuple[MethodDefinition, ...]:
        return tuple(self._methods.values())

    @property
    def subscriptions(self) -> tuple[SubscriptionDefinition, ...]:
        return tuple(self._subscriptions.values())

    @property
    def streams(self) -> tuple[StreamDefinition, ...]:
        return tuple(self._streams.values())

    @property
    def sockets(self) -> tuple[SocketDefinition, ...]:
        return tuple(self._sockets.values())

    @property
    def error_registry(self) -> ErrorRegistry:
        return self._error_registry

    def method(self, name: str) -> MethodDefinition:
        try:
            return self._methods[name]
        except KeyError as error:
            raise MethodNotFoundError(name) from error

    def _check_stream_controls(self) -> None:
        operation_names = set(self._methods) | set(self._subscriptions)
        for stream, suffix in product(self._subscriptions.values(), ("open", "cancel")):
            control = f"{stream.name}.{suffix}"
            if control in operation_names:
                raise ProtocolDefinitionError(
                    f"Message stream control collides with an operation: {control}"
                )

    def _declared_errors(self) -> tuple[AnyError, ...]:
        operations = chain[MethodDefinition | SubscriptionDefinition](
            self.methods, self.subscriptions
        )
        return tuple(
            dict.fromkeys(
                chain.from_iterable(operation.raises for operation in operations)
            )
        )


def method_definition(
    *,
    name: str,
    function: Any,
    handler_name: str,
    summary: str | None,
    raises: tuple[AnyError, ...],
    connection: str | None,
    timeout_seconds: float | None = None,
    has_timeout: bool = False,
    idempotent: bool = False,
    request_name: str | None = None,
    params_name: str | None = None,
    gates: tuple[GateStep, ...] = (),
    connection_variables: tuple[str, ...] = (),
) -> MethodDefinition:
    request_name = request_name or f"{pascal_case(handler_name)}Request"
    params_name = params_name if params_name is not None else name
    extra = _gate_inputs(
        function, gates, name, connection_variables=connection_variables
    )
    signature = _router_params_model(function, params_name, "method", extra=extra)
    params_parameter = signature.parameter
    params_origin = (
        get_type_hints(function, include_extras=True)[params_parameter]
        if params_parameter is not None
        else None
    )
    return MethodDefinition(
        timeout_seconds=timeout_seconds,
        _has_timeout=has_timeout,
        idempotent=idempotent,
        name=name,
        handler_name=handler_name,
        request_name=request_name,
        params=signature.model,
        result=_result_annotation(function),
        summary=summary,
        raises=raises,
        connection=connection,
        function=function,
        injected_parameters=signature.injected,
        params_parameter=params_parameter,
        params_origin=params_origin,
        params_fields=signature.fields,
        params_default=signature.default,
        path_parameters=signature.path_parameters,
        path_model=signature.path_model,
        gates=call_gates(
            gates,
            function,
            operation=name,
            added=extra,
            connection_variables=connection_variables,
        ),
        gate_fields=tuple(param.name for param in extra),
    )


def subscription_definition(
    *,
    name: str,
    function: FunctionType,
    summary: str | None,
    raises: tuple[AnyError, ...] = (),
    gates: tuple[GateStep, ...] = (),
    connection_variables: tuple[str, ...] = (),
) -> SubscriptionDefinition:
    if not inspect.isasyncgenfunction(function):
        raise ProtocolDefinitionError(
            f"Message stream {function.__qualname__} must be an async generator"
        )
    hints = get_type_hints(function, include_extras=True)
    payload = stream_payload(function, "Message stream")
    declared = _stream_annotation(payload)
    resumable = get_origin(declared) is Resumable
    if resumable:
        (payload,) = get_args(declared)
    adapter = TypeAdapter(payload)
    adapter.json_schema()
    extra = _gate_inputs(
        function, gates, name, connection_variables=connection_variables
    )
    signature = _router_params_model(function, name, "message stream", extra=extra)
    params_parameter = signature.parameter
    if resumable and signature.model is not None:
        properties = signature.model.model_json_schema().get("properties", {})
        if "x-canon-after" in properties:
            raise ProtocolDefinitionError("x-canon-after is reserved for stream resume")
    return SubscriptionDefinition(
        name=name,
        params=signature.model,
        payload=payload,
        function=function,
        resume_parameter=resume_parameter(
            tuple(p.name for p in signature.injected if p.dependency is Resume),
            resumable=resumable,
        ),
        injected_parameters=tuple(
            p for p in signature.injected if p.dependency is not Resume
        ),
        params_parameter=params_parameter,
        params_origin=(
            hints[params_parameter] if params_parameter is not None else None
        ),
        summary=summary,
        raises=raises,
        params_fields=signature.fields,
        params_default=signature.default,
        path_parameters=signature.path_parameters,
        path_model=signature.path_model,
        gates=call_gates(
            gates,
            function,
            operation=name,
            added=extra,
            connection_variables=connection_variables,
        ),
        gate_fields=tuple(param.name for param in extra),
    )


def stream_definition(  # noqa: C901, PLR0912 -- validates each option in order
    *,
    name: str,
    function: FunctionType,
    media_type: str,
    summary: str | None,
    input_media_type: str | None = None,
) -> StreamDefinition:
    qualname = function.__qualname__
    hints, injected, path_parameters = _split_parameters(function)
    counts = Counter(parameter.dependency for parameter in injected)
    for dependency in (BinaryInput, BinaryOutput):
        if counts[dependency] > 1:
            raise ProtocolDefinitionError(
                f"Binary stream {qualname} injects {dependency.__name__} more than once"
            )
    has_input = BinaryInput in counts
    has_output = BinaryOutput in counts
    result = hints.get("return")
    if inspect.isasyncgenfunction(function):
        if stream_payload(function, "Binary stream") is not bytes:
            raise ProtocolDefinitionError(
                f"Binary stream {qualname} must yield bytes and be annotated "
                "as AsyncIterator[bytes]"
            )
        if has_input or has_output:
            raise ProtocolDefinitionError(
                f"Binary stream {qualname} is an async generator and cannot "
                "inject BinaryInput or BinaryOutput; write an async "
                "function that injects them and calls `await output.send(frame)` "
                "instead of yielding"
            )
        direction = StreamDirection.SERVER_TO_CLIENT
    elif inspect.iscoroutinefunction(function):
        if not (has_input or has_output):
            raise ProtocolDefinitionError(
                f"Binary stream {qualname} must be an async generator "
                "yielding bytes or an async function that injects "
                "BinaryInput and/or BinaryOutput"
            )
        if result is not None and result is not type(None):
            raise ProtocolDefinitionError(
                f"Binary stream {qualname} must return None; send output "
                "frames through BinaryOutput"
            )
        if has_input and has_output:
            direction = StreamDirection.BIDIRECTIONAL
        elif has_input:
            direction = StreamDirection.CLIENT_TO_SERVER
        else:
            direction = StreamDirection.SERVER_TO_CLIENT
    else:
        raise ProtocolDefinitionError(
            f"Binary stream {qualname} must be an async generator or an async function"
        )
    if input_media_type is not None and not has_input:
        raise ProtocolDefinitionError(
            f"Binary stream {qualname} declares input_media_type but does "
            "not inject BinaryInput"
        )
    if not has_input:
        resolved_input_media_type = None
    elif input_media_type is not None:
        resolved_input_media_type = input_media_type
    else:
        resolved_input_media_type = media_type
    return StreamDefinition(
        name=name,
        function=function,
        media_type=media_type,
        summary=summary,
        injected_parameters=injected,
        direction=direction,
        input_media_type=resolved_input_media_type,
        path_parameters=tuple(parameter.name for parameter in path_parameters),
        path_model=path_params_model(function, hints, path_parameters),
    )


def stream_payload(function: FunctionType, kind: str) -> Any:
    annotation = get_type_hints(function, include_extras=True).get("return")
    annotation = _stream_annotation(annotation)
    if get_origin(annotation) not in (AsyncIterator, AsyncGenerator) or not get_args(
        annotation
    ):
        raise ProtocolDefinitionError(f"{kind} must return AsyncIterator[Payload]")
    payload = get_args(annotation)[0]
    normalized = _stream_annotation(payload)
    if normalized is Any or (
        get_origin(normalized) in (Union, UnionType)
        and any(
            _stream_annotation(item) in (bytes, Any) for item in get_args(normalized)
        )
    ):
        raise ProtocolDefinitionError(
            f"{kind} payload must unambiguously declare bytes or serializable messages"
        )
    if normalized is bytes:
        return bytes
    return resolve_alias(payload) if isinstance(normalized, type) else payload


def socket_definition(  # noqa: C901 -- validates each option in order
    *,
    name: str,
    function: FunctionType,
    protocol: SocketProtocol | None,
    summary: str | None,
) -> SocketDefinition:
    qualname = function.__qualname__
    if not inspect.iscoroutinefunction(function):
        raise ProtocolDefinitionError(f"WebSocket {qualname} must be an async function")
    hints, injected, path_parameters = _split_parameters(function)
    socket_parameters = [
        (p, resolve_alias(p.dependency))
        for p in injected
        if _is_socket(resolve_alias(p.dependency))
    ]
    if len(socket_parameters) > 1 or (not socket_parameters and not path_parameters):
        raise ProtocolDefinitionError(
            f"WebSocket {qualname} must inject Socket exactly once "
            "or accept a typed message parameter"
        )
    message_contract = None
    message_parameter = None
    payload_types = None
    messages: tuple[MessageType, ...] = (MessageType.TEXT,)
    socket_type: type[Socket[Any, Any]] = Socket
    result = hints.get("return")
    if not socket_parameters:
        parameter, *path_parameters = path_parameters
        if (
            parameter.kind
            not in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            )
            or parameter.default is not inspect.Parameter.empty
        ):
            raise ProtocolDefinitionError(
                "Socket message parameters must be required and passable by name"
            )
        incoming = hints[parameter.name]
        if incoming is Any or result is Any or result is None:
            raise ProtocolDefinitionError(
                "Socket message handlers need concrete message and return annotations"
            )
        payload_types = (incoming, result)
        message_parameter = parameter.name
    else:
        socket_parameter, annotation = socket_parameters[0]
        payload_types = _socket_payload_types(annotation)
        if payload_types is None:
            socket_type = annotation
            messages = _SOCKET_MESSAGES[annotation]
        injected = tuple(_socket_injection(p, socket_parameter) for p in injected)
        if result is not None and result is not type(None):
            raise ProtocolDefinitionError(
                f"WebSocket {qualname} must return None; send messages through Socket"
            )
    if payload_types is not None:
        incoming, outgoing = payload_types
        if resolve_alias(incoming) is Any or resolve_alias(outgoing) is Any:
            raise ProtocolDefinitionError(
                "Typed sockets need concrete incoming and outgoing annotations"
            )
        if protocol is not None and protocol.encoding != "json":
            raise ProtocolDefinitionError("Typed sockets require JSON encoding")
        try:
            message_contract = SocketMessages.create(incoming, outgoing)
            message_contract.client.json_schema()
            message_contract.server.json_schema(mode="serialization")
        except (PydanticSchemaGenerationError, TypeError, ValueError) as error:
            raise ProtocolDefinitionError(
                "Invalid typed socket message types"
            ) from error
    return SocketDefinition(
        name=name,
        function=function,
        messages=messages,
        summary=summary,
        injected_parameters=injected,
        path_parameters=tuple(parameter.name for parameter in path_parameters),
        path_model=path_params_model(function, hints, path_parameters, kind="socket"),
        protocol=protocol,
        message_contract=message_contract,
        message_parameter=message_parameter,
        socket_type=socket_type,
    )


def check_path_model(
    path_model: type[BaseModel] | None, variables: tuple[str, ...]
) -> None:
    if path_model is None:
        return
    if not isinstance(path_model, type) or not issubclass(path_model, BaseModel):
        raise ProtocolDefinitionError("WebSocket path_model must be a Pydantic model")
    if not issubclass(path_model, WebSocketPathParams) and set(
        path_model.model_fields
    ) != set(variables):
        raise ProtocolDefinitionError(
            f"WebSocket path_model fields must match path variables {variables!r}"
        )


def check_path_inputs(
    path_model: type[BaseModel] | None,
    variables: tuple[str, ...],
    path: str,
    *,
    kind: str,
) -> None:
    if path_model is None or not issubclass(path_model, WebSocketPathParams):
        return
    missing = path_model.missing_path_inputs(variables, local=True)
    if missing:
        raise ProtocolDefinitionError(
            f"WebSocket {kind} parameters "
            f"{', '.join(sorted(missing))} are not path variables of {path!r}; "
            "annotate dependencies as Inject[T]"
        )


def _socket_payload_types(annotation: Any) -> tuple[Any, ...] | None:
    arguments = get_args(annotation)
    if not arguments:
        return None
    if len(arguments) != 2:
        raise ProtocolDefinitionError(
            "Typed sockets must inject Socket[Incoming, Outgoing]"
        )
    return arguments


def _gate_inputs(
    function: FunctionType,
    gates: tuple[GateStep, ...],
    name: str,
    *,
    connection_variables: tuple[str, ...],
) -> tuple[inspect.Parameter, ...]:
    try:
        extra = operation_inputs(function, gates, operation=name)
    except ConfigurationError as error:
        raise ProtocolDefinitionError(str(error)) from error
    bound = []
    for param in extra:
        if param.name in connection_variables and not is_path_parameter(
            param.annotation
        ):
            param = param.replace(annotation=Annotated[param.annotation, Path()])
        bound.append(param)
    return tuple(bound)


def _router_params_model(
    function: Any, name: str, kind: str, *, extra: tuple[inspect.Parameter, ...]
) -> _ParamsModel:
    hints, injected, parameters = _split_parameters(function)
    parameters.extend(extra)
    hints.update((p.name, p.annotation) for p in extra)
    path_parameters = [p for p in parameters if is_path_parameter(hints[p.name])]
    wire_parameters = [p for p in parameters if p not in path_parameters]
    path_model = (
        path_params_model(function, hints, path_parameters, kind=f"WebSocket {kind}")
        if path_parameters
        else None
    )
    path_names = tuple(parameter.name for parameter in path_parameters)
    if not wire_parameters:
        return _ParamsModel(None, None, (), injected, path_names, path_model)
    if len(wire_parameters) == 1:
        parameter = wire_parameters[0]
        annotation = hints[parameter.name]
        if parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD and is_model_type(
            annotation
        ):
            copy_default = (
                None
                if parameter.default is inspect.Parameter.empty
                else partial(deepcopy, parameter.default)
            )
            return _ParamsModel(
                annotation,
                parameter.name,
                (),
                injected,
                path_names,
                path_model,
                copy_default,
            )
    fields: dict[str, Any] = {}
    for parameter in wire_parameters:
        if parameter.kind not in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            raise ProtocolDefinitionError(
                f"WebSocket {kind} {function.__qualname__} parameter "
                f"{parameter.name!r} must be passable by name"
            )
        default = (
            ... if parameter.default is inspect.Parameter.empty else parameter.default
        )
        fields[parameter.name] = (hints[parameter.name], default)
    try:
        model = create_model(
            f"{pascal_case(name.replace('.', '_'))}Params",
            __config__=ConfigDict(extra="forbid"),
            **fields,
        )
    except (PydanticSchemaGenerationError, NameError, TypeError) as error:
        raise ProtocolDefinitionError(
            f"WebSocket {kind} {function.__qualname__} has unsupported params: {error}"
        ) from error
    return _ParamsModel(model, None, tuple(fields), injected, path_names, path_model)


def _split_parameters(
    function: Any,
) -> _SplitParameters:
    parameters = tuple(inspect.signature(function).parameters.values())
    hints = get_type_hints(function, include_extras=True)
    injected: list[InjectedParameter] = []
    wire_parameters: list[inspect.Parameter] = []
    for parameter in parameters:
        annotation = hints.get(parameter.name)
        if annotation is None:
            raise ProtocolDefinitionError(
                f"WebSocket handler {function.__qualname__} parameter "
                f"{parameter.name!r} needs an annotation"
            )
        try:
            dependency = injected_parameter(parameter.name, annotation)
        except TypeError as error:
            raise ProtocolDefinitionError(str(error)) from error
        if dependency is None:
            if uses_depends(parameter.default, annotation):
                raise ProtocolDefinitionError(
                    f"WebSocket handler {function.__qualname__} parameter "
                    f"{parameter.name!r} uses Depends, which never runs here. "
                    "Use Inject[T] for a service or the value of a gate."
                )
            wire_parameters.append(parameter)
            continue
        if parameter.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            raise ProtocolDefinitionError(
                f"Injected parameter {parameter.name!r} must be passable by name"
            )
        if parameter.default is not inspect.Parameter.empty:
            raise ProtocolDefinitionError(
                f"Injected parameter {parameter.name!r} cannot have a default"
            )
        injected.append(dependency)
    return _SplitParameters(hints, tuple(injected), wire_parameters)


def _result_annotation(function: Any) -> Any:
    result = get_type_hints(function, include_extras=True).get("return")
    if result is None:
        raise ProtocolDefinitionError(
            f"WebSocket handler {function.__qualname__} needs a return annotation"
        )
    return result


def _stream_annotation(annotation: Any) -> Any:
    while True:
        if isinstance(annotation, TypeAliasType):
            annotation = annotation.__value__
        elif get_origin(annotation) is Annotated:
            annotation = get_args(annotation)[0]
        else:
            return annotation


def _unique[
    DefinitionT: (
        MethodDefinition,
        SubscriptionDefinition,
        StreamDefinition,
        SocketDefinition,
    )
](kind: str, definitions: Iterable[DefinitionT]) -> dict[str, DefinitionT]:
    unique: dict[str, DefinitionT] = {}
    for definition in definitions:
        if definition.name in unique:
            raise ProtocolDefinitionError(
                f"Duplicate WebSocket {kind}: {definition.name}"
            )
        unique[definition.name] = definition
    return unique


class _ParamsModel(NamedTuple):
    model: type[BaseModel] | None
    parameter: str | None
    fields: tuple[str, ...]
    injected: tuple[InjectedParameter, ...]
    path_parameters: tuple[str, ...]
    path_model: type[BaseModel] | None
    default: Callable[[], Any] | None = None


class _SplitParameters(NamedTuple):
    # smelt: ignore[typing/untyped-dict-field] -- get_type_hints result
    hints: dict[str, Any]
    injected: tuple[InjectedParameter, ...]
    wire: list[inspect.Parameter]


_SOCKET_MESSAGES: dict[type[Socket[Any, Any]], tuple[MessageType, ...]] = {
    Socket: (MessageType.TEXT, MessageType.BINARY),
    TextSocket: (MessageType.TEXT,),
    BinarySocket: (MessageType.BINARY,),
}


def _is_socket(dependency: Any) -> bool:
    if isinstance(dependency, type):
        return dependency in _SOCKET_MESSAGES
    return get_origin(dependency) is Socket


def _socket_injection(
    parameter: InjectedParameter, socket_parameter: InjectedParameter
) -> InjectedParameter:
    if parameter is socket_parameter:
        return InjectedParameter(parameter.name, Socket)
    return parameter
