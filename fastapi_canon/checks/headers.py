import ast
import re
from collections.abc import Iterator
from http import HTTPStatus
from typing import NamedTuple

from .inventory import Module, Problem
from .syntax import (
    FunctionNode,
    bound_value,
    executed_nodes,
    is_generator,
    keyword_value,
    local_bindings,
)

_IGNORED_HEADERS = frozenset(
    {
        "content-type",
        "content-length",
        "cache-control",
        "expires",
        "pragma",
        "vary",
        "access-control-allow-origin",
        "access-control-expose-headers",
        "content-security-policy",
        "cross-origin-embedder-policy",
        "cross-origin-opener-policy",
        "cross-origin-resource-policy",
        "permissions-policy",
        "referrer-policy",
        "strict-transport-security",
        "x-content-type-options",
        "x-frame-options",
        "x-accel-buffering",
    }
)
_FACTORIES = frozenset(
    {
        "fastapi_canon.CanonResponse",
        "fastapi_canon.response.CanonResponse",
    }
)
_RESPONSES = ("starlette.responses.Response", "fastapi.Response")
_FILES = ("starlette.responses.FileResponse", "fastapi.responses.FileResponse")
_STATUS_CONSTANT = re.compile(r"(?:fastapi|starlette)\.status\.HTTP_(\d{3})_\w+")


class _Contract(NamedTuple):
    status: int
    headers: frozenset[str]


class _Header(NamedTuple):
    line: int
    name: str


def check_response_headers(
    module: Module, handler: FunctionNode, decorator: ast.Call, *, router: ast.Call
) -> Iterator[Problem]:
    response = keyword_value(decorator, "response")
    if (
        response is None
        or is_generator(handler)
        or any(
            kw.arg in {"responses", "openapi_extra"}
            for kw in (*decorator.keywords, *router.keywords)
        )
    ):
        return
    contract = _contract(module, response)
    if contract is None:
        return
    documented = {*contract.headers, *_IGNORED_HEADERS}
    for line, name in sorted(_sent(module, handler, contract.status)):
        if name.lower() not in documented:
            documented.add(name.lower())
            yield module.problem(
                "routing/undocumented-response-header",
                line,
                f"Add {name} to headers= of the CanonResponse on {handler.name}.",
            )


def _contract(module: Module, response: ast.expr) -> _Contract | None:
    scope, call = module.source.value(response, module.name)
    if not isinstance(call, ast.Call) or any(kw.arg is None for kw in call.keywords):
        return None
    factory = module.source.resolve(call.func, scope) or ""
    if _FACTORIES.isdisjoint({factory, factory.rpartition(".")[0]}):
        return None
    status = 204 if factory.endswith(".empty") else 200
    if explicit := keyword_value(call, "status"):
        status = _status(module, explicit, scope)
    headers = _declared(module, keyword_value(call, "headers"), scope)
    return None if headers is None or not status else _Contract(status, headers)


def _declared(
    module: Module, headers: ast.expr | None, scope: str
) -> frozenset[str] | None:
    if headers is None:
        return frozenset()
    scope, value = module.source.value(headers, scope)
    match value:
        case ast.List(elts=items) | ast.Tuple(elts=items) | ast.Dict(keys=items):
            names = [_text(module, item, scope).lower() for item in items]
            return frozenset(names) if all(names) else None
    return None


def _sent(module: Module, handler: FunctionNode, status: int) -> Iterator[_Header]:
    bindings = local_bindings(handler)
    nodes = executed_nodes(handler.body)
    returned = [
        node.value for node in nodes if isinstance(node, ast.Return) and node.value
    ]
    keys: list[ast.expr] = []
    for value in returned:
        if _keeps_status(module, value, status, nodes=nodes, bindings=bindings):
            call = bound_value(value, bindings)
            keys.extend(_constructor_keys(module, call))
            yield from _filename(module, call)
    for node in nodes:
        match node:
            case ast.Subscript(
                value=ast.Attribute(value=ast.Name(id=name) as owner, attr="headers"),
                slice=key,
                ctx=ast.Store(),
            ) if (
                len(bindings.get(name, ())) == 1
                and _reaches_client(module, handler, owner, returned=returned)
                and _keeps_status(module, owner, status, nodes=nodes, bindings=bindings)
            ):
                keys.append(key)
    for key in keys:
        dynamic = isinstance(key, ast.Name) and key.id in bindings
        if not dynamic and (text := _text(module, key, module.name)):
            yield _Header(key.lineno, text)


def _constructor_keys(module: Module, call: ast.expr | None) -> Iterator[ast.expr]:
    if isinstance(call, ast.Call) and _is_response(module, module.resolve(call.func)):
        headers = keyword_value(call, "headers")
        if isinstance(headers, ast.Dict):
            yield from filter(None, headers.keys)


def _filename(module: Module, call: ast.expr | None) -> Iterator[_Header]:
    if not isinstance(call, ast.Call):
        return
    filename = keyword_value(call, "filename")
    if filename is None or ast.unparse(filename) == "None":
        return
    if module.source.library_subclass(module.resolve(call.func), _FILES):
        yield _Header(filename.lineno, "Content-Disposition")


def _reaches_client(
    module: Module,
    handler: FunctionNode,
    response: ast.Name,
    *,
    returned: list[ast.expr],
) -> bool:
    def inferred(node: ast.expr) -> bool:
        return _is_response(module, module.source.receiver(node, module.name, handler))

    if not inferred(response):
        return False
    if any(isinstance(item, ast.Name) and item.id == response.id for item in returned):
        return True
    parameters = (*handler.args.args, *handler.args.kwonlyargs)
    if all(item.arg != response.id for item in parameters):
        return False
    if any(map(inferred, returned)):
        return False
    return handler.returns is None or not _is_response(
        module, module.source.annotation(handler.returns, module.name)
    )


def _keeps_status(
    module: Module,
    response: ast.expr,
    status: int,
    *,
    nodes: list[ast.AST],
    bindings: dict[str, list[ast.expr | None]],
) -> bool:
    statuses: list[ast.expr] = []
    call = bound_value(response, bindings)
    if isinstance(call, ast.Call):
        explicit = [kw.value for kw in call.keywords if kw.arg in {"status_code", None}]
        statuses.extend(explicit or call.args[1:2])
    for node in nodes:
        match node:
            case ast.Assign(
                targets=[ast.Attribute(value=owner, attr="status_code")], value=value
            ) if ast.dump(owner) == ast.dump(response):
                statuses.append(value)
    return all(_status(module, item, module.name) == status for item in statuses)


def _is_response(module: Module, name: str | None) -> bool:
    return bool(name) and module.source.library_subclass(name or "", _RESPONSES)


def _text(module: Module, node: ast.expr | None, scope: str) -> str:
    if node is None:
        return ""
    _, value = module.source.value(node, scope)
    match value:
        case ast.Constant(value=str(text)):
            return text
    return ""


def _status(module: Module, node: ast.expr, scope: str) -> int:
    scope, value = module.source.value(node, scope)
    match value:
        case ast.Constant(value=int(status)):
            return status
    name = module.source.resolve(value, scope) or ""
    if constant := _STATUS_CONSTANT.fullmatch(name):
        return int(constant[1])
    return HTTPStatus.__members__.get(name.removeprefix("http.HTTPStatus."), 0)
