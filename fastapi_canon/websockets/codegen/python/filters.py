from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields

from fastapi_canon.codegen import python_identifier as identifier
from fastapi_canon.codegen import schema_name
from fastapi_canon.websockets.codegen.bindings import SocketBinding
from fastapi_canon.websockets.codegen.ir import (
    BinaryStreamDecl,
    ConnectionDecl,
    ConnectionVariableDecl,
    EnumDecl,
    ModelDecl,
    ParamDecl,
    Primitive,
    PrimitiveType,
    SocketDecl,
    TypeExpr,
)
from fastapi_canon.websockets.codegen.options import (
    PythonClientOptions,
    SocketProtocolName,
)

from .annotations import (
    input_parameter,
    parameter_annotation,
    type_alias,
    type_annotation,
)
from .naming import api_class_name, constant, model_names
from .source import Imports, docstring, literal, tuple_literal

UNTYPED_SOCKETS: dict[tuple[str, ...], str] = {
    ("text",): "Socket[str, str]",
    ("binary",): "Socket[bytes, bytes | bytearray | memoryview]",
}


def socket_binding(
    socket: SocketDecl, bound: Mapping[SocketProtocolName, SocketBinding]
) -> SocketBinding | None:
    return None if socket.protocol is None else bound.get(socket.protocol.name)


def template_filters(
    imports: Imports,
    options: PythonClientOptions,
    bound: Mapping[SocketProtocolName, SocketBinding] = {},
) -> _TemplateFilters:
    return _TemplateFilters(
        socket_binding=lambda socket: socket_binding(socket, bound),
        socket_return_type=lambda socket: (
            f"Socket[{type_annotation(socket.server_message, imports)}, "
            f"{type_annotation(socket.client_message, imports)}]"
            if socket.client_message is not None
            else UNTYPED_SOCKETS.get(socket.message_types, "Socket")
        ),
        annotation=lambda expression: type_annotation(expression, imports),
        api_class=api_class_name,
        constant=constant,
        compact_variable_replace=lambda variable: (
            len(
                "        endpoint_url = endpoint_url.replace("
                + literal(f"{{{variable.name}}}")
                + ", "
                + identifier(variable.name)
                + ")"
            )
            <= 88
        ),
        docstring=docstring,
        enum_decl=lambda declaration: isinstance(declaration, EnumDecl),
        type_alias=lambda declaration: type_alias(declaration, imports),
        wrap_constructor=_wrap_constructor,
        route_declaration=lambda route: _typed_constructor(
            route.method_member,
            "WebSocketRouteInfo",
            (
                "None"
                if route.params_model is None
                else schema_name(route.params_model),
                type_annotation(route.result, imports),
            ),
        ),
        message_stream_declaration=lambda event: _typed_constructor(
            constant(event.wire_name),
            "WebSocketStreamInfo",
            (type_annotation(event.payload, imports),),
        ),
        identifier=identifier,
        literal=literal,
        model_decl=lambda declaration: isinstance(declaration, ModelDecl),
        stream_connection=lambda stream: _stream_connection(stream, imports, options),
        null_type=_is_null,
        options_literal=lambda values: literal(dict(values)),
        placeholder=lambda value: literal(f"{{{value}}}"),
        parameter_annotation=lambda parameter, optional: parameter_annotation(
            parameter, imports, options, optional=optional
        ),
        route_params=lambda route: (
            "None" if route.params_model is None else schema_name(route.params_model)
        ),
        schema_name=schema_name,
        connection_subprotocols=_connection_subprotocols,
        tuple_literal=tuple_literal,
        input_annotation=lambda item: _input_annotation(item, imports, options),
        input_parameter=lambda item: _input_parameter(item, imports, options),
    )


def _connection_subprotocols(connection: ConnectionDecl) -> str:
    if connection.transport is None:
        return "()"
    return tuple_literal(connection.transport.subprotocols)


def _typed_constructor(name: str, constructor: str, arguments: tuple[str, ...]) -> str:
    annotation = ", ".join(arguments)
    inline = f"{name}: {constructor}[{annotation}] = {constructor}("
    if len(inline) <= 88 or len(f"{name}: {constructor}[{annotation}] = (") <= 88:
        return inline
    items = f"    {annotation}"
    if len(items) > 88:
        items = "\n".join(f"    {argument}," for argument in arguments)
    return f"{name}: {constructor}[\n{items}\n] = {constructor}("


def _wrap_constructor(statement: str) -> str:
    lines = statement.strip().splitlines()
    if len(lines[0]) <= 88:
        return "\n".join(lines)
    prefix, value = lines[0].split(" = ", 1)
    body = "\n".join(f"    {line}" for line in (value, *lines[1:]))
    return f"{prefix} = (\n{body}\n)"


def _stream_connection(
    stream: BinaryStreamDecl,
    imports: Imports,
    options: PythonClientOptions,
) -> str:
    if stream.direction == "client-to-server":
        name = "BinarySender"
    elif stream.direction == "bidirectional":
        name = "BinaryChannel"
    else:
        name = "BinaryReceiver"
    imports.add(f"{options.package}.streams", name)
    return name


@dataclass(frozen=True, slots=True, kw_only=True)
class _TemplateFilters:
    socket_binding: Callable[..., object]
    socket_return_type: Callable[..., object]
    annotation: Callable[..., object]
    api_class: Callable[..., object]
    constant: Callable[..., object]
    compact_variable_replace: Callable[..., object]
    docstring: Callable[..., object]
    enum_decl: Callable[..., object]
    type_alias: Callable[..., object]
    wrap_constructor: Callable[..., object]
    route_declaration: Callable[..., object]
    message_stream_declaration: Callable[..., object]
    identifier: Callable[..., object]
    literal: Callable[..., object]
    model_decl: Callable[..., object]
    stream_connection: Callable[..., object]
    null_type: Callable[..., object]
    options_literal: Callable[..., object]
    placeholder: Callable[..., object]
    parameter_annotation: Callable[..., object]
    route_params: Callable[..., object]
    schema_name: Callable[..., object]
    connection_subprotocols: Callable[..., object]
    tuple_literal: Callable[..., object]
    input_annotation: Callable[..., object]
    input_parameter: Callable[..., object]

    def mapping(self) -> Mapping[str, Callable[..., object]]:
        return {field.name: getattr(self, field.name) for field in fields(self)}


def _input_annotation(
    item: ConnectionVariableDecl | ParamDecl,
    imports: Imports,
    options: PythonClientOptions,
) -> str:
    imports.add(f"{options.package}.models", *model_names(item.type))
    return type_annotation(item.type, imports)


def _input_parameter(
    item: ConnectionVariableDecl | ParamDecl,
    imports: Imports,
    options: PythonClientOptions,
) -> str:
    imports.add(f"{options.package}.models", *model_names(item.type))
    return input_parameter(item, imports)


def _is_null(expression: TypeExpr) -> bool:
    return (
        isinstance(expression, PrimitiveType) and expression.primitive is Primitive.NULL
    )
