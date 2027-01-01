import ast
from collections.abc import Iterator

from .annotations import annotation
from .inventory import PYDANTIC_MODELS, Module, Problem
from .syntax import FunctionNode, is_generator, keyword_value

_JSON = "starlette.responses.JSONResponse"
_RESPONSE = "starlette.responses.Response"
_BODYLESS = {
    "fastapi.status.HTTP_204_NO_CONTENT",
    "fastapi.status.HTTP_304_NOT_MODIFIED",
    "starlette.status.HTTP_204_NO_CONTENT",
    "starlette.status.HTTP_304_NOT_MODIFIED",
    "http.HTTPStatus.NO_CONTENT",
    "http.HTTPStatus.NOT_MODIFIED",
}
_ROOT_MODELS = {"pydantic.RootModel", "pydantic.root_model.RootModel"}
_MODELS = PYDANTIC_MODELS | _ROOT_MODELS
_RAW_RESPONSES = {
    _RESPONSE,
    "starlette.responses.FileResponse",
    "starlette.responses.HTMLResponse",
    "starlette.responses.PlainTextResponse",
    "starlette.responses.RedirectResponse",
    "starlette.responses.StreamingResponse",
}


def check_responses(
    module: Module,
    handler: FunctionNode,
    decorator: ast.Call,
    *,
    router: ast.Call,
    scope: str,
    sse: bool,
) -> Iterator[Problem]:
    if not sse:
        yield from _return_model(module, handler, decorator, router=router, scope=scope)
    if not any(kw.arg is None for kw in decorator.keywords):
        yield from _response_class(
            module, handler, decorator, router=router, scope=scope, sse=sse
        )


def _return_model(
    module: Module,
    handler: FunctionNode,
    decorator: ast.Call,
    *,
    router: ast.Call,
    scope: str,
) -> Iterator[Problem]:
    if handler.returns is None or is_generator(handler):
        return
    result = annotation(module, handler.returns)
    if _canonical(result.name) in _RAW_RESPONSES:
        return
    if result.name in {"builtins.list", "typing.List"} and len(result.arguments) == 1:
        result = annotation(module, result.arguments[0], scope=result.scope)
    if result.name in _ROOT_MODELS and result.arguments:
        return
    bases = module.source.mro(result.name) or ()
    if not _MODELS.isdisjoint(bases[1:]):
        return
    if _non_json(module, decorator, router=router, scope=scope):
        return
    yield module.problem(
        "routing/pydantic-return-model",
        handler.returns.lineno,
        f"Annotate the JSON result of {handler.name} with a concrete Pydantic model "
        "or a list of models, such as Job or list[Job].",
    )


def _non_json(
    module: Module, decorator: ast.Call, *, router: ast.Call, scope: str
) -> bool:
    status = keyword_value(decorator, "status_code")
    if isinstance(status, ast.Constant) and status.value in {204, 304}:
        return True
    if status and module.resolve(status) in _BODYLESS:
        return True
    if explicit := keyword_value(decorator, "response_class"):
        return _canonical(module.resolve(explicit)) in _RAW_RESPONSES
    if response := keyword_value(decorator, "response"):
        return _contract_class(module, response) == _RESPONSE
    if default := keyword_value(router, "default_response_class"):
        return _canonical(module.source.resolve(default, scope) or "") in _RAW_RESPONSES
    return False


def _response_class(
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
