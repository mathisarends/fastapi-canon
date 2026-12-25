import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from fastapi_canon.codegen import schema_name, typescript_identifier
from fastapi_canon.websockets.codegen.ir import (
    BinaryStreamDecl,
    EnumLiteralType,
    ListType,
    LiteralType,
    MapType,
    MessageStreamDecl,
    NamedType,
    Primitive,
    PrimitiveType,
    RouteDecl,
    SocketDecl,
    TypeExpr,
    UnionType,
)

from .naming import property_key
from .syntax import TS_WIDTH, connection_variable_type


@dataclass(frozen=True, slots=True)
class MethodSignature:
    params: str | None
    options: str
    returns: str
    wrapped_options: tuple[str, ...] = ()

    @property
    def parameters(self) -> tuple[str, ...]:
        return (self.options,) if self.params is None else (self.params, self.options)

    @property
    def arguments(self) -> tuple[str, ...]:
        return ("options",) if self.params is None else ("params", "options")


def method_signature(op: RouteDecl | MessageStreamDecl) -> str:
    signature = call_signature(op, model_name=schema_name)
    prefix = "async " if isinstance(op, RouteDecl) and is_null(op.result) else ""
    name = f"  {prefix}{typescript_identifier(op.operation_name)}"
    suffix = f"): {signature.returns} {{"
    inline = f"{name}({', '.join(signature.parameters)}{suffix}"
    if len(inline) <= TS_WIDTH:
        return inline
    wrapped = signature.wrapped_options
    if not wrapped:
        body = "".join(f"    {p},\n" for p in signature.parameters)
        return f"{name}(\n{body}  {suffix}"
    if signature.params is None:
        return f"{name}(" + "\n  ".join(wrapped) + suffix
    options = "\n".join(f"    {line}" for line in wrapped)
    return f"{name}(\n    {signature.params},\n{options},\n  {suffix}"


def call_signature(
    op: RouteDecl | MessageStreamDecl, *, model_name: Callable[[str], str]
) -> MethodSignature:
    params = None
    takes_params = (
        isinstance(op, MessageStreamDecl) or op.params or op.accepts_extra_params
    )
    if op.params_model is not None and takes_params:
        model = model_name(op.params_model)
        if op.params_optional:
            params = f"params?: {model}"
        else:
            default = "" if any(p.required for p in op.params) else " = {}"
            params = f"params: {model}{default}"
    if isinstance(op, RouteDecl):
        options = "options?: WebSocketRequestOptions"
        result = "void" if is_null(op.result) else ts_type(op.result, model_name)
        return MethodSignature(params, options, f"Promise<{result}>")
    result = f"WebSocketStream<{ts_type(op.payload, model_name)}>"
    return MethodSignature(
        params,
        f"options?: {{ {'; '.join(_STREAM_OPTIONS)} }}",
        f"Promise<{result}>",
        wrapped_options=(
            "options?: {",
            *(f"  {field};" for field in _STREAM_OPTIONS),
            "}",
        ),
    )


def stream_connections(streams: Iterable[BinaryStreamDecl]) -> list[str]:
    connections = {stream_connection(stream) for stream in streams}
    return sorted(connections)


def stream_signature(stream: BinaryStreamDecl) -> str:
    return socket_signature(stream, f"Promise<{stream_connection(stream)}>")


def stream_connection(stream: BinaryStreamDecl) -> str:
    if stream.direction == "client-to-server":
        return "BinarySender"
    if stream.direction == "bidirectional":
        return "BinaryChannel"
    return "BinaryReceiver"


def socket_signature(
    stream: BinaryStreamDecl | SocketDecl,
    returns: str,
    *,
    options_type: str | None = None,
) -> str:
    name = typescript_identifier(stream.operation_name)
    fields = [
        f"readonly {typescript_identifier(variable.name)}"
        f"{'' if variable.required else '?'}: "
        f"{connection_variable_type(variable)}"
        for variable in stream.call_variables
    ]
    fields.extend(
        f"readonly {typescript_identifier(item.name)}{'' if item.required else '?'}: "
        f"{ts_type(item.type)}"
        for item in stream.query
    )
    args = []
    if fields:
        required = any(item.required for item in stream.call_variables) or any(
            item.required for item in stream.query
        )
        marker = "" if required else "?"
        path = f"input{marker}: {{ {'; '.join(fields)} }}"
        if len(path) + 5 > TS_WIDTH:
            body = "".join(f"      {field};\n" for field in fields)
            path = f"input{marker}: {{\n{body}    }}"
        args.append(path)
    options = "{ readonly signal?: AbortSignal }"
    if options_type:
        options = f"{options_type} & {options}"
    args.append(f"options?: {options}")
    inline = f"  {name}({', '.join(args)}): {returns} {{"
    if len(inline) <= TS_WIDTH:
        return inline
    if not fields and not options_type:
        return (
            f"  {name}(options?: {{\n"
            "    readonly signal?: AbortSignal;\n"
            f"  }}): {returns} {{"
        )
    params = "".join(f"    {arg},\n" for arg in args)
    return f"  {name}(\n{params}  ): {returns} {{"


def socket_type(socket: SocketDecl) -> str:
    if socket.client_message is None or socket.server_message is None:
        return _UNTYPED_SOCKETS.get(socket.message_types, "Socket")
    incoming = ts_type(socket.server_message)
    outgoing = ts_type(socket.client_message)
    return f"Socket<{incoming}, {outgoing}>"


def bound_socket(socket: SocketDecl) -> str:
    assert socket.server_message is not None
    assert socket.client_message is not None
    incoming = ts_type(socket.server_message, _socket_model)
    outgoing = ts_type(socket.client_message, _socket_model)
    prefix = f"  {property_key(socket.name)}: Socket<"
    inline = f"{prefix}{incoming}, {outgoing}>;"
    if len(inline) <= TS_WIDTH:
        return inline
    return f"{prefix}\n    {incoming},\n    {outgoing}\n  >;"


def _socket_model(name: str) -> str:
    return f'import("./models.js").{schema_name(name)}'


def ts_type(  # noqa: PLR0911 -- one branch per schema form
    expression: TypeExpr, model_name: Callable[[str], str] = schema_name
) -> str:
    match expression:
        case PrimitiveType():
            return _PRIMITIVES[expression.primitive]
        case NamedType():
            return model_name(expression.name)
        case LiteralType():
            return json.dumps(expression.value)
        case EnumLiteralType():
            return f"typeof {model_name(expression.enum)}.{expression.member}"
        case ListType(item=UnionType()):
            return f"({ts_type(expression.item, model_name)})[]"
        case ListType():
            return f"{ts_type(expression.item, model_name)}[]"
        case MapType():
            return f"Record<string, {ts_type(expression.value, model_name)}>"
        case UnionType():
            members = dict.fromkeys(ts_type(m, model_name) for m in expression.members)
            return " | ".join(members)
    raise TypeError(f"Unsupported type: {type(expression).__name__}")


def stream_endpoint(stream: BinaryStreamDecl, core: str) -> str:
    return _socket_endpoint(
        stream,
        f"binaryStreams.{typescript_identifier(stream.name)}",
        core,
        function="resolveStreamEndpoint",
    )


def socket_handle_endpoint(socket: SocketDecl, core: str) -> str:
    return _socket_endpoint(
        socket,
        f"sockets.{typescript_identifier(socket.name)}",
        core,
        function="resolveSocketEndpoint",
    )


def _socket_endpoint(
    stream: BinaryStreamDecl | SocketDecl, info: str, core: str, *, function: str
) -> str:
    indent = " " * 6
    head = [info, f"{core}.variables"]
    if stream.query:
        return _queried_endpoint(stream, head, function=function)
    if not stream.call_variables:
        inline = f"{indent}{function}({', '.join(head)}),"
        if len(inline) <= TS_WIDTH:
            return inline
        args = "".join(f"{indent}  {arg},\n" for arg in head)
        return f"{indent}{function}(\n{args}{indent}),"
    fields = [
        f"{property_key(variable.name)}: {input_value(variable.name)},"
        for variable in stream.call_variables
    ]
    hugged = f"{indent}{function}({', '.join(head)}, {{"
    if len(hugged) <= TS_WIDTH:
        body = "".join(f"{indent}  {field}\n" for field in fields)
        return f"{hugged}\n{body}{indent}}}),"
    args = "".join(f"{indent}  {arg},\n" for arg in head)
    body = "".join(f"{indent}    {field}\n" for field in fields)
    return f"{indent}{function}(\n{args}{indent}  {{\n{body}{indent}  }},\n{indent}),"


def _queried_endpoint(
    stream: BinaryStreamDecl | SocketDecl, head: list[str], *, function: str
) -> str:
    indent = " " * 6
    lines = [f"{indent}{function}(", *(f"{indent}  {arg}," for arg in head)]
    for names in (
        [variable.name for variable in stream.call_variables],
        [item.name for item in stream.query],
    ):
        if not names:
            lines.append(f"{indent}  {{}},")
            continue
        lines.append(f"{indent}  {{")
        lines.extend(
            f"{indent}    {property_key(name)}: {input_value(name)}," for name in names
        )
        lines.append(f"{indent}  }},")
    return "\n".join((*lines, f"{indent}),"))


_STREAM_OPTIONS = (
    "readonly signal?: AbortSignal",
    "readonly onReopen?: () => void | Promise<void>",
)


def is_null(expression: TypeExpr) -> bool:
    return (
        isinstance(expression, PrimitiveType) and expression.primitive is Primitive.NULL
    )


def is_discriminator(name: str, expression: TypeExpr) -> bool:
    return name == "type" and isinstance(expression, LiteralType | EnumLiteralType)


def input_value(name: str) -> str:
    return "input?." + typescript_identifier(name)


_UNTYPED_SOCKETS: dict[tuple[str, ...], str] = {
    ("text",): "Socket<string, string>",
    ("binary",): "Socket<ArrayBuffer, ArrayBuffer | ArrayBufferView>",
}

_PRIMITIVES = {
    Primitive.STRING: "string",
    Primitive.INTEGER: "number",
    Primitive.NUMBER: "number",
    Primitive.BOOLEAN: "boolean",
    Primitive.NULL: "null",
    Primitive.UUID: "string",
    Primitive.DATETIME: "string",
    Primitive.ANY: "unknown",
}
