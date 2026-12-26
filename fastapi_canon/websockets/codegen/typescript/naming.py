import json
import re
from collections.abc import Iterable
from itertools import chain

from fastapi_canon.codegen import (
    pascal_case,
    schema_name,
    typescript_identifier,
)
from fastapi_canon.websockets.codegen.ir import (
    ConnectionVariableDecl,
    MessageStreamDecl,
    ParamDecl,
    RouteDecl,
    TypeExpr,
    named_types,
)
from fastapi_canon.websockets.codegen.names import NamespaceViewNode


def route_key(route: RouteDecl | MessageStreamDecl) -> str:
    return typescript_identifier(route.wire_name)


def api_file(node: NamespaceViewNode) -> str:
    return f"namespaces/{typescript_identifier(node.path[0])}.ts"


def property_key(value: str) -> str:
    return value if VALID_IDENTIFIER.fullmatch(value) else json.dumps(value)


def api_class_name(path: tuple[str, ...]) -> str:
    return "".join(pascal_case(segment) for segment in path) + "Namespace"


def route_models(routes: Iterable[RouteDecl]) -> set[str]:
    names: set[str] = set()
    for route in routes:
        if route.params_model is not None and (
            route.params or route.accepts_extra_params
        ):
            names.add(schema_name(route.params_model))
        names.update(referenced_models(route.result))
    return names


def input_models(*inputs: ConnectionVariableDecl | ParamDecl) -> set[str]:
    return set(chain.from_iterable(referenced_models(item.type) for item in inputs))


def referenced_models(expression: TypeExpr) -> set[str]:
    return {schema_name(name) for name in named_types(expression)}


VALID_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
