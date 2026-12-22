from __future__ import annotations

import keyword
from itertools import chain

from fastapi_canon.websockets.codegen.ir import (
    BinaryStreamDecl,
    ClientIr,
    NotificationDecl,
    RouteDecl,
    SocketDecl,
    TypeExpr,
    UnsupportedSchemaError,
    named_types,
)
from fastapi_canon.websockets.codegen.names import (
    NamespaceViewNode,
    pascal_case,
    snake_case,
)
from fastapi_canon.websockets.codegen.options import PythonClientOptions

from .source import literal


def schema_name(value: str) -> str:
    name = pascal_case(value)
    if not name:
        raise UnsupportedSchemaError(
            f"Cannot derive a Python class name from {value!r}"
        )
    if name[0].isdigit():
        name = f"_{name}"
    return name


def model_names(expression: TypeExpr) -> set[str]:
    return {schema_name(name) for name in named_types(expression)}


def constant(value: str) -> str:
    return identifier(value).upper()


def api_class_name(path: tuple[str, ...]) -> str:
    return "".join(pascal_case(segment) for segment in path)


def namespaces_module(options: PythonClientOptions) -> str:
    return f"{options.package}.namespaces"


def api_file(node: NamespaceViewNode) -> str:
    return f"namespaces/{identifier(node.path[0])}.py"


def discriminator_field(wire_name: str) -> str:
    return f"Field(discriminator={literal(model_field_name(wire_name))})"


def model_field_name(wire_name: str) -> str:
    name = identifier(wire_name)
    if name.startswith("_"):
        return f"field{name}"
    if name in {"model_config", "model_validate", "model_dump", "model_rebuild"}:
        return f"{name}_"
    return name


def identifier(value: str) -> str:
    identifier = snake_case(value)
    if not identifier:
        raise UnsupportedSchemaError(
            f"Cannot derive a Python identifier from {value!r}"
        )
    if identifier[0].isdigit():
        identifier = f"_{identifier}"
    if keyword.iskeyword(identifier):
        identifier = f"{identifier}_"
    return identifier


def named_error_codes(ir: ClientIr) -> tuple[str, ...]:
    codes: dict[str, None] = {}
    for route in chain[RouteDecl | NotificationDecl](ir.operations, ir.notifications):
        for error in route.errors:
            if error.name is not None:
                codes.setdefault(error.code, None)
    return tuple(codes)


def python_path(
    operation: RouteDecl | NotificationDecl | BinaryStreamDecl | SocketDecl,
) -> tuple[str, ...]:
    return tuple(map(identifier, (*operation.path, operation.operation_name)))
