from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from itertools import chain
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from fastapi_canon.errors import CanonError

type TypeExpr = (
    PrimitiveType
    | LiteralType
    | EnumLiteralType
    | NamedType
    | ListType
    | MapType
    | UnionType
)
type Declaration = EnumDecl | ModelDecl | AliasDecl


class UnsupportedSchemaError(CanonError):
    pass


class Primitive(StrEnum):
    STRING = "string"
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"
    NULL = "null"
    UUID = "uuid"
    DATETIME = "datetime"
    ANY = "any"


@dataclass(frozen=True, slots=True)
class PrimitiveType:
    primitive: Primitive


@dataclass(frozen=True, slots=True)
class LiteralType:
    value: str | int | bool


@dataclass(frozen=True, slots=True)
class EnumLiteralType:
    enum: str
    member: str


@dataclass(frozen=True, slots=True)
class NamedType:
    name: str


@dataclass(frozen=True, slots=True)
class ListType:
    item: TypeExpr


@dataclass(frozen=True, slots=True)
class MapType:
    value: TypeExpr


@dataclass(frozen=True, slots=True)
class UnionType:
    members: tuple[TypeExpr, ...]
    discriminator: str | None = None


@dataclass(frozen=True, slots=True)
class EnumMember:
    name: str
    value: str | int


@dataclass(frozen=True, slots=True)
class EnumDecl:
    name: str
    members: tuple[EnumMember, ...]
    integral: bool = False


@dataclass(frozen=True, slots=True)
class FieldDecl:
    name: str
    type: TypeExpr
    required: bool
    default: Any = None
    has_default: bool = False


@dataclass(frozen=True, slots=True)
class ModelDecl:
    name: str
    fields: tuple[FieldDecl, ...]
    closed: bool = False
    problem: bool = False
    additional_properties: TypeExpr | None = None

    @property
    def always_sent(self) -> tuple[str, ...]:
        return tuple(
            field.name
            for field in self.fields
            if field.has_default
            and (field.required or isinstance(field.type, LiteralType))
        )


@dataclass(frozen=True, slots=True)
class AliasDecl:
    name: str
    target: TypeExpr


@dataclass(frozen=True, slots=True)
class ParamDecl:
    name: str
    type: TypeExpr
    required: bool
    default: Any = None
    has_default: bool = False


@dataclass(frozen=True, slots=True)
class RouteDecl:
    wire_name: str
    operation_name: str
    path: tuple[str, ...]
    method_member: str
    params: tuple[ParamDecl, ...]
    params_model: str | None
    result: TypeExpr
    summary: str = ""
    description: str = ""
    tags: tuple[str, ...] = ()
    errors: tuple[ErrorDecl, ...] = ()
    connection: str | None = None
    deprecated: bool = False
    idempotent: bool = False
    params_optional: bool = False
    accepts_extra_params: bool = False
    session: str | None = None

    @property
    def name(self) -> str:
        return self.operation_name


@dataclass(frozen=True, slots=True)
class ErrorDecl:
    numeric_code: int
    code: str
    message: str
    details: TypeExpr
    problem_type: str

    @property
    def name(self) -> str:
        return self.code

    @property
    def data(self) -> TypeExpr:
        return self.details


@dataclass(frozen=True, slots=True)
class ConnectionVariableDecl:
    name: str
    default: str
    description: str = ""
    enum: tuple[str, ...] = ()
    type: TypeExpr = PrimitiveType(Primitive.STRING)

    @property
    def required(self) -> bool:
        return self.default == f"{{{self.name}}}"


@dataclass(frozen=True, slots=True)
class TransportDecl:
    type: str
    message_encoding: str | None = None
    subprotocols: tuple[str, ...] = ()
    options: tuple[tuple[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class ConnectionDecl:
    name: str
    url: str
    summary: str = ""
    description: str = ""
    variables: tuple[ConnectionVariableDecl, ...] = ()
    transport: TransportDecl | None = None
    call_variables: tuple[ConnectionVariableDecl, ...] = ()


@dataclass(frozen=True, slots=True)
class BinaryStreamDecl:
    wire_name: str
    operation_name: str
    path: tuple[str, ...]
    url: str
    media_type: str | None
    summary: str = ""
    description: str = ""
    tags: tuple[str, ...] = ()
    variables: tuple[ConnectionVariableDecl, ...] = ()
    subprotocols: tuple[str, ...] = ()
    direction: str = "server-to-client"
    input_media_type: str | None = None
    call_variables: tuple[ConnectionVariableDecl, ...] = ()
    query: tuple[ParamDecl, ...] = ()

    @property
    def name(self) -> str:
        return self.wire_name

    @property
    def has_input(self) -> bool:
        return self.direction != "server-to-client"

    @property
    def has_output(self) -> bool:
        return self.direction != "client-to-server"


@dataclass(frozen=True, slots=True)
class SocketProtocolDecl:
    name: str
    encoding: str = "json"
    version: str | None = None
    schemas: tuple[str, ...] = ()

    def resolve_schemas(self, base: str | Path | None) -> tuple[str, ...]:
        if base is None:
            return self.schemas
        root = _base_uri(base)
        return tuple(urljoin(root, schema) for schema in self.schemas)


@dataclass(frozen=True, slots=True)
class SocketDecl:
    wire_name: str
    operation_name: str
    path: tuple[str, ...]
    url: str
    message_types: tuple[str, ...]
    summary: str = ""
    description: str = ""
    variables: tuple[ConnectionVariableDecl, ...] = ()
    subprotocols: tuple[str, ...] = ()
    call_variables: tuple[ConnectionVariableDecl, ...] = ()
    protocol: SocketProtocolDecl | None = None
    client_message: TypeExpr | None = None
    server_message: TypeExpr | None = None
    query: tuple[ParamDecl, ...] = ()

    @property
    def name(self) -> str:
        return self.wire_name


@dataclass(frozen=True, slots=True)
class ApiNode:
    segment: str
    path: tuple[str, ...]
    operations: tuple[RouteDecl, ...] = ()
    streams: tuple[BinaryStreamDecl, ...] = ()
    children: tuple[ApiNode, ...] = ()
    sockets: tuple[SocketDecl, ...] = ()


@dataclass(frozen=True, slots=True)
class MessageStreamDecl:
    wire_name: str
    operation_name: str
    path: tuple[str, ...]
    payload: TypeExpr
    summary: str = ""
    connection: str | None = None
    params_model: str | None = None
    params_optional: bool = False
    params: tuple[ParamDecl, ...] = ()
    errors: tuple[ErrorDecl, ...] = ()
    accepts_extra_params: bool = False
    session: str | None = None
    resumable: bool = False


@dataclass(frozen=True, slots=True)
class ClientIr:
    title: str
    version: str
    protocol_version: int | None = None
    heartbeat: bool = False
    request_metadata: bool = False
    connections: tuple[ConnectionDecl, ...] = ()
    declarations: tuple[Declaration, ...] = ()
    root_operations: tuple[RouteDecl, ...] = ()
    api: tuple[ApiNode, ...] = ()
    message_streams: tuple[MessageStreamDecl, ...] = ()
    binary_streams: tuple[BinaryStreamDecl, ...] = ()
    sockets: tuple[SocketDecl, ...] = ()

    @property
    def dedicated_only(self) -> bool:
        shared = self.connections or self.operations or self.message_streams
        return not shared and bool(self.sockets or self.binary_streams)

    @property
    def empty(self) -> bool:
        return not any(
            (self.operations, self.message_streams, self.binary_streams, self.sockets)
        )

    @property
    def models(self) -> tuple[ModelDecl, ...]:
        return tuple(
            declaration
            for declaration in self.declarations
            if isinstance(declaration, ModelDecl)
        )

    @property
    def operations(self) -> tuple[RouteDecl, ...]:
        return self.root_operations + tuple(
            chain.from_iterable(node.operations for node in _walk_api(self.api))
        )


def named_types(expression: TypeExpr) -> set[str]:
    match expression:
        case NamedType():
            return {expression.name}
        case EnumLiteralType():
            return {expression.enum}
        case ListType():
            return named_types(expression.item)
        case MapType():
            return named_types(expression.value)
        case UnionType():
            return set(chain.from_iterable(map(named_types, expression.members)))
    return set()


def additional_properties(schema: dict[str, Any]) -> TypeExpr | None:
    value = schema.get("additionalProperties")
    return type_expression(value) if value is True or isinstance(value, dict) else None


def type_expression(
    schema: dict[str, Any] | bool,  # noqa: FBT001 -- JSON Schema allows boolean schemas
) -> TypeExpr:
    if isinstance(schema, bool):
        return PrimitiveType(Primitive.ANY)
    if "$ref" in schema:
        return NamedType(ref_name(schema))
    if "const" in schema:
        return LiteralType(schema["const"])
    if "enum" in schema:
        literals = tuple(LiteralType(value) for value in schema["enum"])
        return literals[0] if len(literals) == 1 else UnionType(literals)
    variants = schema.get("anyOf") or schema.get("oneOf")
    if variants:
        return UnionType(
            tuple(type_expression(variant) for variant in variants),
            discriminator=schema.get("discriminator", {}).get("propertyName"),
        )
    return _primitive(schema)


def ref_name(schema: Mapping[str, Any]) -> str:
    return str(schema["$ref"].rsplit("/", 1)[-1])


def call_inputs(
    operation: BinaryStreamDecl | SocketDecl,
) -> tuple[ConnectionVariableDecl | ParamDecl, ...]:
    return (*operation.call_variables, *operation.query)


def connect_variables(ir: ClientIr) -> tuple[ConnectionVariableDecl, ...]:
    merged: dict[str, ConnectionVariableDecl] = {}
    for declaration in chain[ConnectionDecl | BinaryStreamDecl | SocketDecl](
        ir.connections, ir.binary_streams, ir.sockets
    ):
        for variable in declaration.variables:
            if variable in declaration.call_variables:
                continue
            previous = merged.get(variable.name)
            if previous is None:
                merged[variable.name] = variable
            elif previous.type != variable.type:
                merged[variable.name] = replace(
                    previous, enum=(), type=PrimitiveType(Primitive.STRING)
                )
    return tuple(merged.values())


def member_name(value: str | int) -> str:
    if isinstance(value, int):
        sign = "NEG_" if value < 0 else ""
        return f"VALUE_{sign}{abs(value)}"
    identifier = re.sub(r"\W", "_", value)
    if identifier[:1].isdigit():
        identifier = f"_{identifier}"
    return identifier.upper()


def _primitive(schema: dict[str, Any]) -> TypeExpr:
    schema_type = schema.get("type")
    if schema_type == "string":
        return PrimitiveType(
            _STRING_FORMATS.get(schema.get("format", ""), Primitive.STRING)
        )
    if schema_type == "array":
        return ListType(type_expression(schema.get("items", {})))
    if schema_type == "object":
        return MapType(type_expression(schema.get("additionalProperties", {})))
    if schema_type in _SCALARS:
        return PrimitiveType(_SCALARS[schema_type])
    return PrimitiveType(Primitive.ANY)


def _base_uri(base: str | Path) -> str:
    if isinstance(base, str) and len(urlsplit(base).scheme) > 1:
        return base
    return Path(base).resolve().as_uri()


def _walk_api(nodes: tuple[ApiNode, ...]) -> Iterable[ApiNode]:
    for node in nodes:
        yield node
        yield from _walk_api(node.children)


_SCALARS = {
    "integer": Primitive.INTEGER,
    "number": Primitive.NUMBER,
    "boolean": Primitive.BOOLEAN,
    "null": Primitive.NULL,
}

_STRING_FORMATS = {
    "uuid": Primitive.UUID,
    "date-time": Primitive.DATETIME,
}


def named_error_codes(ir: ClientIr) -> tuple[str, ...]:
    codes: dict[str, None] = {}
    for route in chain[RouteDecl | MessageStreamDecl](
        ir.operations, ir.message_streams
    ):
        for error in route.errors:
            if error.name is not None:
                codes.setdefault(error.code, None)
    return tuple(codes)
