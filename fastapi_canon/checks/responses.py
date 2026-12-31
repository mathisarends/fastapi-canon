import ast
from collections.abc import Iterator

from .inventory import Module, Problem
from .syntax import FunctionNode, is_generator, keyword_value

_JSON = "starlette.responses.JSONResponse"
_RESPONSE = "starlette.responses.Response"


def check_response_class(
    module: Module,
    handler: FunctionNode,
    decorator: ast.Call,
    *,
    router: ast.Call,
    scope: str,
    sse: bool,
) -> Iterator[Problem]:
    explicit = keyword_value(decorator, "response_class")
    if explicit is None or not (name := module.resolve(explicit)):
        return
    response = keyword_value(decorator, "response")
    expected: str | None
    if sse:
        expected = "fastapi.sse.EventSourceResponse"
    elif response is not None:
        expected = _contract_class(module, response)
    elif default := keyword_value(router, "default_response_class"):
        expected = module.source.resolve(default, scope)
    elif (
        any(kw.arg is None for kw in router.keywords)
        or module.source.has_router_parent(router)
        or is_generator(handler)
    ):
        return
    else:
        expected = _JSON
    if expected and _canonical(name) == _canonical(expected):
        yield module.problem(
            "redundancy/response-class",
            explicit.lineno,
            f"Omit response_class. The default is already {ast.unparse(explicit)}.",
        )


def _canonical(name: str) -> str:
    if name == "fastapi.Response":
        return _RESPONSE
    if name.startswith("fastapi.responses."):
        return "starlette.responses." + name.removeprefix("fastapi.responses.")
    return name


def _contract_class(module: Module, response: ast.expr) -> str | None:
    scope, value = module.source.value(response, module.name)
    if not isinstance(value, ast.Call):
        return None
    factory = module.source.resolve(value.func, scope)
    match factory:
        case "fastapi_canon.CanonResponse.json":
            return _JSON
        case "fastapi_canon.CanonResponse.empty" | "fastapi_canon.CanonResponse.sse":
            return _RESPONSE
        case (
            "fastapi_canon.CanonResponse.binary" | "fastapi_canon.CanonResponse.stream"
        ):
            media = value.args[0] if value.args else keyword_value(value, "media_type")
        case "fastapi_canon.CanonResponse":
            media = keyword_value(value, "media_type")
        case _:
            return None
    if not isinstance(media, ast.Constant):
        return None
    content = str(media.value).lower()
    return (
        _JSON
        if content == "application/json" or content.endswith("+json")
        else _RESPONSE
    )
