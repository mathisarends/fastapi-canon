import ast
import sys
from collections.abc import Iterator
from typing import NamedTuple

from .annotations import Annotation, annotation
from .inventory import PYDANTIC_MODELS, Module, Problem
from .operations import RouterBinding
from .source import SourceIndex
from .syntax import FunctionNode, is_dotted, is_generator, keyword_value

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
    "fastapi.sse.EventSourceResponse",
    "starlette.responses.FileResponse",
    "starlette.responses.HTMLResponse",
    "starlette.responses.PlainTextResponse",
    "starlette.responses.RedirectResponse",
    "starlette.responses.StreamingResponse",
}
_JSON_RESPONSES = {
    _JSON,
    "starlette.responses.ORJSONResponse",
    "starlette.responses.UJSONResponse",
}


class _Ancestry(NamedTuple):
    bases: frozenset[str]
    unresolved: str


def check_return_model(
    module: Module,
    handler: FunctionNode,
    decorator: ast.Call,
    *,
    binding: RouterBinding,
) -> Iterator[Problem]:
    if binding.sse or handler.returns is None or is_generator(handler):
        return
    result = annotation(module, handler.returns)
    if _raw(module.source, result.name):
        return
    if result.name in {"builtins.list", "typing.List"} and len(result.arguments) == 1:
        result = annotation(module, result.arguments[0], scope=result.scope)
    if result.name in _ROOT_MODELS and result.arguments:
        return
    ancestry = _ancestry(module.source, result.name)
    if not _MODELS.isdisjoint(ancestry.bases):
        return
    if _non_json(module, decorator, router=binding.router, scope=binding.scope):
        return
    yield module.problem(
        "routing/pydantic-return-model",
        handler.returns.lineno,
        _repair(handler.name, result, ancestry.unresolved),
    )


def _repair(handler: str, result: Annotation, unresolved: str) -> str:
    node = result.node
    if isinstance(node, ast.Constant) and node.value is None:
        return (
            f"{handler} sends JSON null. Set status_code=204 for an empty response "
            "or return a Pydantic model."
        )
    if not result.name and node is not None and is_dotted(node):
        unresolved = ast.unparse(node)
    if unresolved:
        return (
            f"Cannot resolve {unresolved} to check whether {handler} returns a "
            "Pydantic model. Add its import root to reference-roots under "
            "[checks.structure]."
        )
    return (
        f"Annotate the JSON result of {handler} with a concrete Pydantic model "
        "or a list of models, such as Job or list[Job]."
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
        return _raw(module.source, module.resolve(explicit))
    if response := keyword_value(decorator, "response"):
        return _contract_class(module, response) == _RESPONSE
    if default := keyword_value(router, "default_response_class"):
        return _raw(module.source, module.source.resolve(default, scope) or "")
    return False


def _raw(source: SourceIndex, name: str) -> bool:
    names = {name, *_ancestry(source, name).bases}
    return not _RAW_RESPONSES.isdisjoint(map(_canonical, names))


def _ancestry(source: SourceIndex, name: str) -> _Ancestry:
    bases: set[str] = set()
    unresolved = ""
    pending = [name] if name else []
    while pending:
        current = pending.pop()
        definition = source.definitions.get(current)
        if definition is None:
            if not _known(source, current):
                unresolved = unresolved or current
            continue
        if not isinstance(definition.node, ast.ClassDef):
            continue
        for node in definition.node.bases:
            base = node.value if isinstance(node, ast.Subscript) else node
            resolved = source.resolve(base, definition.module)
            if resolved is None:
                unresolved = unresolved or ast.unparse(base)
            elif resolved not in bases:
                bases.add(resolved)
                pending.append(resolved)
    return _Ancestry(frozenset(bases), unresolved)


def _known(source: SourceIndex, name: str) -> bool:
    if name in _MODELS or _canonical(name) in _RAW_RESPONSES | _JSON_RESPONSES:
        return True
    package = name.partition(".")[0]
    return package not in source.packages and (
        package == "typing_extensions" or package in sys.stdlib_module_names
    )


def check_response_class(
    module: Module,
    handler: FunctionNode,
    decorator: ast.Call,
    *,
    binding: RouterBinding,
) -> Iterator[Problem]:
    if any(kw.arg is None for kw in decorator.keywords):
        return
    explicit = keyword_value(decorator, "response_class")
    if explicit is None or not (name := module.resolve(explicit)):
        return
    router = binding.router
    response = keyword_value(decorator, "response")
    expected: str | None
    if binding.sse:
        expected = "fastapi.sse.EventSourceResponse"
    elif response is not None:
        expected = _contract_class(module, response)
    elif default := keyword_value(router, "default_response_class"):
        expected = module.source.resolve(default, binding.scope)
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
