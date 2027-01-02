import ast
from collections.abc import Iterator, Sequence
from typing import NamedTuple

from .annotations import annotation
from .inventory import PYDANTIC_MODELS, Module, Problem
from .source import SourceIndex
from .syntax import (
    FunctionNode,
    keyword_value,
    parameter_defaults,
    parsed_annotation,
    subscript_items,
    union_members,
)

_ANNOTATED = {"typing.Annotated", "typing_extensions.Annotated"}
_LITERALS = {"typing.Literal", "typing_extensions.Literal"}
_CONTAINERS = {
    "builtins.list",
    "typing.List",
    "typing.Optional",
    "typing.Union",
    "typing_extensions.Optional",
    "typing_extensions.Union",
}
_CONFIGS = {"pydantic.ConfigDict", "pydantic.config.ConfigDict", "builtins.dict"}
_SOURCES = {"Cookie", "Depends", "File", "Form", "Header", "Path", "Query", "Security"}
_PACKAGES = {"fastapi", "fastapi.param_functions"}


class _Class(NamedTuple):
    scope: str
    node: ast.ClassDef


def check_unknown_fields(module: Module, handler: FunctionNode) -> Iterator[Problem]:
    source = module.source
    defaults = parameter_defaults(handler.args)
    seen: set[str] = set()
    for parameter in ast.iter_child_nodes(handler.args):
        if not isinstance(parameter, ast.arg) or parameter.annotation is None:
            continue
        default = defaults.get(parameter.arg)
        if default is not None and _other_source(source, default, module.name):
            continue
        for name in _body_models(module, parameter.annotation, module.name):
            yield from _undeclared(module, name, seen)


def _body_models(module: Module, node: ast.expr, scope: str) -> Iterator[str]:
    declared = annotation(module, node, scope=scope)
    if any(
        _other_source(module.source, item, origin) for origin, item in declared.metadata
    ):
        return
    if declared.name in _CONTAINERS:
        for argument in declared.arguments:
            yield from _body_models(module, argument, declared.scope)
    elif declared.name:
        yield declared.name
    elif declared.node is not None:
        members = union_members(declared.node)
        for member in members if len(members) > 1 else ():
            yield from _body_models(module, member, declared.scope)


def _other_source(source: SourceIndex, node: ast.expr, scope: str) -> bool:
    scope, value = source.value(node, scope)
    if not isinstance(value, ast.Call):
        return False
    package, _, name = (source.resolve(value.func, scope) or "").rpartition(".")
    return package in _PACKAGES and name in _SOURCES


def _undeclared(module: Module, name: str, seen: set[str]) -> Iterator[Problem]:
    source = module.source
    if name in seen:
        return
    seen.add(name)
    order = source.mro(name)
    if order is None or PYDANTIC_MODELS.isdisjoint(order):
        return
    classes = [
        _Class(definition.module, definition.node)
        for definition in map(source.definitions.get, order)
        if definition is not None and isinstance(definition.node, ast.ClassDef)
    ]
    if classes and not any(_declares(source, item) for item in classes):
        scope, model = classes[0]
        yield module.at(scope).problem(
            "routing/undeclared-extra-fields",
            model.lineno,
            f"{model.name} drops request fields it does not declare. Set "
            "extra='forbid' in model_config to reject them.",
        )
    for item in classes:
        for field in _field_models(source, item):
            yield from _undeclared(module, field, seen)


def _declares(source: SourceIndex, item: _Class) -> bool:
    if any(keyword.arg in {None, "extra"} for keyword in item.node.keywords):
        return True
    for statement in item.node.body:
        match statement:
            case (
                ast.Assign(targets=[ast.Name(id="model_config")], value=value)
                | ast.AnnAssign(target=ast.Name(id="model_config"), value=value)
            ) if value is not None and _sets_extra(source, value, item.scope):
                return True
    return False


def _sets_extra(source: SourceIndex, node: ast.expr, scope: str) -> bool:
    scope, value = source.value(node, scope)
    match value:
        case ast.Dict(keys=keys):
            return any(
                key is None or (isinstance(key, ast.Constant) and key.value == "extra")
                for key in keys
            )
        case ast.Call() if source.resolve(value.func, scope) in _CONFIGS:
            return keyword_value(value, "extra") is not None or any(
                keyword.arg is None for keyword in value.keywords
            )
    return True


def _field_models(source: SourceIndex, item: _Class) -> Iterator[str]:
    visited: set[ast.expr] = set()
    for statement in item.node.body:
        if (
            isinstance(statement, ast.AnnAssign)
            and isinstance(statement.target, ast.Name)
            and statement.target.id != "model_config"
        ):
            yield from _named(source, statement.annotation, item.scope, visited=visited)


def _named(
    source: SourceIndex, node: ast.expr, scope: str, *, visited: set[ast.expr]
) -> Iterator[str]:
    parsed = parsed_annotation(node)
    if parsed is None:
        return
    scope, value = source.value(parsed, scope)
    if value in visited:
        return
    visited.add(value)
    if name := source.resolve(value, scope):
        yield name
    for part in _parts(source, value, scope):
        yield from _named(source, part, scope, visited=visited)


def _parts(source: SourceIndex, node: ast.expr, scope: str) -> Sequence[ast.expr]:
    match node:
        case ast.Subscript(value=origin):
            name = source.resolve(origin, scope)
            items = subscript_items(node)
            if name in _LITERALS:
                return ()
            return items[:1] if name in _ANNOTATED else [origin, *items]
        case ast.BinOp(op=ast.BitOr()):
            return union_members(node)
        case ast.List(elts=items) | ast.Tuple(elts=items):
            return items
    return ()
