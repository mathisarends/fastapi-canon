import ast
from collections.abc import Iterator
from typing import NamedTuple

from .inventory import Module, Problem
from .syntax import FunctionNode, parsed_annotation, subscript_items


class Annotation(NamedTuple):
    name: str
    scope: str
    arguments: tuple[ast.expr, ...] = ()
    metadata: tuple[tuple[str, ast.expr], ...] = ()
    node: ast.expr | None = None


def check_annotations(module: Module, handler: FunctionNode) -> Iterator[Problem]:
    for arg in ast.iter_child_nodes(handler.args):
        if not isinstance(arg, ast.arg):
            continue
        if arg.annotation is None or annotation(module, arg.annotation).name in {
            "typing.Any",
            "typing_extensions.Any",
        }:
            yield module.problem(
                "routing/missing-parameter-annotation",
                arg.lineno,
                f"Give parameter {arg.arg!r} of {handler.name} a concrete type.",
            )
    if handler.returns is None:
        yield module.problem(
            "routing/missing-return-annotation",
            handler.lineno,
            f"Annotate the return type of {handler.name}.",
        )


def annotation(
    module: Module, node: ast.expr, *, scope: str | None = None
) -> Annotation:
    if scope is None:
        scope = module.name
    seen: set[ast.expr] = set()
    metadata: tuple[tuple[str, ast.expr], ...] = ()
    while node not in seen:
        seen.add(node)
        parsed = parsed_annotation(node)
        if parsed is None:
            break
        scope, value = module.source.value(parsed, scope)
        if not isinstance(value, ast.Subscript):
            name = module.source.resolve(value, scope)
            return Annotation(name or "", scope, metadata=metadata, node=value)
        name = module.source.resolve(value.value, scope)
        items = subscript_items(value)
        if name not in {"typing.Annotated", "typing_extensions.Annotated"}:
            return Annotation(name or "", scope, tuple(items), metadata)
        if not items:
            break
        metadata += tuple((scope, item) for item in items[1:])
        node = items[0]
    return Annotation("", scope)
