from __future__ import annotations

from fastapi_canon.codegen import (
    pascal_case,
    schema_name,
)
from fastapi_canon.codegen import (
    python_identifier as identifier,
)
from fastapi_canon.websockets.codegen.ir import (
    BinaryStreamDecl,
    MessageStreamDecl,
    RouteDecl,
    SocketDecl,
    TypeExpr,
    named_types,
)
from fastapi_canon.websockets.codegen.names import NamespaceViewNode
from fastapi_canon.websockets.codegen.options import PythonClientOptions

from .source import literal


def model_names(expression: TypeExpr) -> set[str]:
    return {schema_name(name) for name in named_types(expression)}


def constant(value: str) -> str:
    return identifier(value).upper()


def default_client_name(title: str) -> str:
    return f"{pascal_case(title)}Client"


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


def python_path(
    operation: RouteDecl | MessageStreamDecl | BinaryStreamDecl | SocketDecl,
) -> tuple[str, ...]:
    return tuple(map(identifier, (*operation.path, operation.operation_name)))
