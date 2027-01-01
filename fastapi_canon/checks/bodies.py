import ast
from collections.abc import Iterator

from .annotations import annotation
from .chunks import only_joined
from .inventory import Module, Problem
from .syntax import FunctionNode, is_generator, keyword_value

_STREAMS = {"collections.abc.AsyncIterator", "typing.AsyncIterator"}
_MARKERS = {
    "fastapi_canon.BinaryBody",
    "fastapi_canon.routing.BinaryBody",
    "fastapi_canon.routing.binary_body.BinaryBody",
}


def check_buffered_body(
    module: Module, handler: FunctionNode, decorator: ast.Call, *, router: ast.Call
) -> Iterator[Problem]:
    if is_generator(handler) or not (_limited(decorator) or _limited(router)):
        return
    for parameter in (*handler.args.args, *handler.args.kwonlyargs):
        if (
            parameter.annotation is not None
            and only_joined(handler.body, parameter.arg)
            and _streams_body(module, parameter.annotation)
        ):
            yield module.problem(
                "routing/prefer-buffered-body",
                parameter.lineno,
                f"Annotate {parameter.arg} as bytes with the same BinaryBody and "
                "use it without joining chunks.",
            )


def _limited(call: ast.Call) -> bool:
    limit = keyword_value(call, "max_body_size")
    return limit is not None and not (
        isinstance(limit, ast.Constant) and limit.value is None
    )


def _streams_body(module: Module, parameter: ast.expr) -> bool:
    declared = annotation(module, parameter)
    return declared.name in _STREAMS and any(
        _marker(module, item, scope) for scope, item in declared.metadata
    )


def _marker(module: Module, node: ast.expr, scope: str) -> bool:
    scope, value = module.source.value(node, scope)
    return (
        isinstance(value, ast.Call)
        and module.source.resolve(value.func, scope) in _MARKERS
    )
