import ast
from collections.abc import Iterator
from http import HTTPStatus

from .inventory import ERRORS, Module, Problem
from .source import ERROR_PRESETS
from .syntax import keyword_value, scope_nodes

_KEYWORDS = {
    "error",
    "status",
    "code",
    "title",
    "detail",
    "data",
    "extensions",
    "extensions_model",
    "headers",
}


def _named_presets() -> dict[str, str]:
    presets = {}
    statuses = {
        **HTTPStatus.__members__,
        "UNPROCESSABLE_CONTENT": HTTPStatus.UNPROCESSABLE_ENTITY,
    }
    for name, status in statuses.items():
        if preset := ERROR_PRESETS.get(status):
            presets[f"http.HTTPStatus.{name}"] = preset
            presets[f"http.HTTPStatus.{name}.value"] = preset
            presets[f"fastapi.status.HTTP_{status.value}_{name}"] = preset
            presets[f"starlette.status.HTTP_{status.value}_{name}"] = preset
    return presets


_NAMED_PRESETS = _named_presets()


def check_error_presets(module: Module) -> Iterator[Problem]:
    if not module.source.syntax(module.name).contains("status"):
        return
    for statement in module.body:
        for node in scope_nodes(statement):
            if isinstance(node, ast.Call) and (preset := _preset(module, node)):
                yield module.problem(
                    "errors/prefer-error-preset",
                    node.lineno,
                    f"Use fastapi_canon.error.{preset}. Omit status= and keep code=.",
                )


def _preset(module: Module, call: ast.Call) -> str | None:
    status = keyword_value(call, "status")
    if status is None or call.args:
        return None
    factory = call.func.value if isinstance(call.func, ast.Subscript) else call.func
    if module.resolve(factory) not in ERRORS or any(
        kw.arg not in _KEYWORDS for kw in call.keywords
    ):
        return None
    scope, value = module.source.value(status, module.name)
    if isinstance(value, ast.Constant) and isinstance(value.value, int):
        return ERROR_PRESETS.get(value.value)
    return _NAMED_PRESETS.get(module.source.resolve(value, scope) or "")
