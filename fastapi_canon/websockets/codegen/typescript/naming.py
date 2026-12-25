import json
import re
from collections.abc import Iterable

from fastapi_canon.websockets.codegen.ir import (
    MessageStreamDecl,
    RouteDecl,
    TypeExpr,
    UnsupportedSchemaError,
    named_types,
)
from fastapi_canon.websockets.codegen.names import (
    NamespaceViewNode,
    camel_case,
    pascal_case,
)


def route_key(route: RouteDecl | MessageStreamDecl) -> str:
    return typescript_identifier(route.wire_name)


def api_file(node: NamespaceViewNode) -> str:
    return f"namespaces/{typescript_identifier(node.path[0])}.ts"


def typescript_identifier(value: str) -> str:
    identifier = camel_case(value)
    if not identifier:
        raise UnsupportedSchemaError(
            f"Cannot derive a TypeScript identifier from {value!r}"
        )
    if identifier[0].isdigit():
        identifier = f"_{identifier}"
    if identifier in _RESERVED_WORDS:
        identifier = f"{identifier}_"
    return identifier


def property_key(value: str) -> str:
    return value if VALID_IDENTIFIER.fullmatch(value) else json.dumps(value)


def api_class_name(path: tuple[str, ...]) -> str:
    return "".join(pascal_case(segment) for segment in path)


def route_models(routes: Iterable[RouteDecl]) -> set[str]:
    names: set[str] = set()
    for route in routes:
        if route.params_model is not None and (
            route.params or route.accepts_extra_params
        ):
            names.add(schema_name(route.params_model))
        names.update(referenced_models(route.result))
    return names


def referenced_models(expression: TypeExpr) -> set[str]:
    return {schema_name(name) for name in named_types(expression)}


def schema_name(value: str) -> str:
    name = pascal_case(value)
    if not name:
        raise UnsupportedSchemaError(
            f"Cannot derive a TypeScript class name from {value!r}"
        )
    if name[0].isdigit():
        name = f"_{name}"
    return name


VALID_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")


_RESERVED_WORDS = frozenset(
    {
        "break",
        "case",
        "class",
        "const",
        "constructor",
        "continue",
        "debugger",
        "default",
        "delete",
        "do",
        "else",
        "enum",
        "export",
        "extends",
        "false",
        "finally",
        "for",
        "function",
        "if",
        "import",
        "in",
        "instanceof",
        "new",
        "null",
        "return",
        "super",
        "switch",
        "this",
        "throw",
        "true",
        "try",
        "typeof",
        "var",
        "void",
        "while",
        "with",
        "yield",
    }
)
