import ast
from collections.abc import Iterator, Sequence

from .analysis import HTTP_ROUTE_METHODS
from .injection import check_dependencies, check_injection, check_providers
from .inventory import NATIVE, ROUTERS, Declaration, Module, Problem
from .syntax import FunctionNode, executed_nodes, keyword_value

_OPERATIONS = HTTP_ROUTE_METHODS | {
    "websocket",
    "socket",
    "stream",
    "webrtc",
    "method",
    "tool",
    "resource",
    "prompt",
}
_RESPONSES = {
    "fastapi.Response",
    "fastapi.responses.Response",
    "starlette.responses.Response",
}
_STATUS = {"fastapi.status.HTTP_204_NO_CONTENT", "starlette.status.HTTP_204_NO_CONTENT"}


def check_handlers(
    module: Module, declarations: Sequence[Declaration]
) -> Iterator[Problem]:
    routers = [
        item.node
        for item in declarations
        if item.kind == "router" and isinstance(item.node, ast.Call)
    ]
    if routers:
        for declaration in declarations:
            if declaration.kind in {"schema", "mapping"}:
                yield module.problem(
                    "routing/contract-in-router",
                    declaration.node.lineno,
                    f"Import {declaration.name} from a separate contract module.",
                )
        for router in routers:
            if module.resolve(router.func) in ROUTERS:
                yield from check_dependencies(module, router)
            if module.feature and module.resolve(router.func) in NATIVE:
                yield module.problem(
                    "routing/prefer-canon-router",
                    router.lineno,
                    "Use fastapi_canon.Router for feature routes.",
                )
    yield from check_providers(module, declarations)
    for statement in module.body:
        if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef):
            yield from _handlers(module, statement)


def _handlers(module: Module, handler: FunctionNode) -> Iterator[Problem]:
    for decorator in handler.decorator_list:
        if not isinstance(decorator, ast.Call) or not isinstance(
            decorator.func, ast.Attribute
        ):
            continue
        method = decorator.func.attr
        receiver = decorator.func.value
        if isinstance(receiver, ast.Attribute) and receiver.attr in {
            "ws",
            "sse",
            "mcp",
        }:
            receiver = receiver.value
        scope, router = module.source.value(receiver, module.name)
        if method not in _OPERATIONS or not isinstance(router, ast.Call):
            continue
        if module.source.resolve(router.func, scope) not in ROUTERS:
            continue
        if handler.returns is None:
            yield module.problem(
                "routing/missing-return-annotation",
                handler.lineno,
                f"Annotate the return type of {handler.name}.",
            )
        yield from check_injection(module, handler)
        yield from check_dependencies(module, decorator)
        yield from _exceptions(module, handler, decorator, router=router)
        yield from _shared(
            module,
            decorator,
            parents=[(scope, router), *module.source.router_ancestors(router)[0]],
        )
        if method in HTTP_ROUTE_METHODS and not any(
            kw.arg is None for kw in decorator.keywords
        ):
            yield from _http(module, handler, decorator, router=router)


def _shared(
    module: Module, decorator: ast.Call, *, parents: list[tuple[str, ast.Call]]
) -> Iterator[Problem]:
    for key, kind in (("requires", "gate"), ("raises", "error")):
        repeated = _symbols(module, decorator, key)
        if not repeated:
            continue
        for scope, router in parents:
            owner = Module(scope, module.source, module.policy)
            inherited = _symbols(owner, router, key)
            for name in sorted(repeated & inherited):
                yield module.problem(
                    f"redundancy/{kind}",
                    decorator.lineno,
                    f"{name} already appears in the router's {key}=.",
                )
            repeated.difference_update(inherited)


def _symbols(module: Module, call: ast.Call, key: str) -> set[str]:
    value = keyword_value(call, key)
    if value is None:
        return set()
    items = value.elts if isinstance(value, ast.List | ast.Tuple) else [value]
    return {resolved for item in items if (resolved := module.resolve(item))}


def _http(
    module: Module, handler: FunctionNode, decorator: ast.Call, *, router: ast.Call
) -> Iterator[Problem]:
    status = keyword_value(decorator, "status_code")
    response = keyword_value(decorator, "response")
    if isinstance(status, ast.Constant) and status.value == 200 and response is None:
        yield module.problem(
            "redundancy/status-code", status.lineno, "Omit the default status_code=200."
        )
    model = keyword_value(decorator, "response_model")
    if (
        model is not None
        and handler.returns is not None
        and not isinstance(model, ast.Constant)
    ) and ast.dump(model) == ast.dump(handler.returns):
        yield module.problem(
            "redundancy/response-model",
            model.lineno,
            "The return annotation already declares this model.",
        )
    namespace = _literal(keyword_value(router, "namespace"))
    name = _literal(keyword_value(decorator, "name")) or handler.name
    operation = _literal(keyword_value(decorator, "operation_id"))
    if namespace and not operation and handler.name.endswith("_" + namespace):
        yield module.problem(
            "naming/handler-name",
            handler.lineno,
            f"{handler.name} repeats the namespace {namespace!r}. Pin published IDs.",
        )
    if namespace and operation == f"{namespace}.{name}":
        yield module.problem(
            "redundancy/operation-id",
            decorator.lineno,
            f"The derived operation ID is already {operation}.",
        )
    if _empty(module, handler, decorator, router=router):
        yield module.problem(
            "routing/prefer-empty-response",
            handler.lineno,
            "Use response=CanonResponse.empty() and return None.",
        )


def _literal(node: ast.expr | None) -> str:
    return (
        node.value
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        else ""
    )


def _empty(
    module: Module, handler: FunctionNode, decorator: ast.Call, *, router: ast.Call
) -> bool:
    if any(
        kw.arg
        in {
            None,
            "responses",
            "response_class",
            "response_model",
            "openapi_extra",
            "route_class",
            "default_response_class",
        }
        for kw in (*decorator.keywords, *router.keywords)
    ):
        return False
    response = keyword_value(decorator, "response")
    if response is not None and not _empty_contract(module, response):
        return False
    status = keyword_value(decorator, "status_code")
    if status is not None and not _no_content(module, status):
        return False
    returns = [
        node for node in executed_nodes(handler.body) if isinstance(node, ast.Return)
    ]
    if len(returns) != 1 or returns[0] is not handler.body[-1]:
        return False
    call = returns[0].value
    if not isinstance(call, ast.Call) or module.resolve(call.func) not in _RESPONSES:
        return False
    return (
        not call.args
        and len(call.keywords) == 1
        and _no_content(module, keyword_value(call, "status_code"))
    )


def _empty_contract(module: Module, node: ast.expr) -> bool:
    if (
        not isinstance(node, ast.Call)
        or module.resolve(node.func) != "fastapi_canon.CanonResponse.empty"
    ):
        return False
    status = keyword_value(node, "status")
    return not node.args and (status is None or _no_content(module, status))


def _no_content(module: Module, value: ast.expr | None) -> bool:
    if isinstance(value, ast.Constant):
        return value.value == 204
    return value is not None and module.resolve(value) in _STATUS


def _exceptions(
    module: Module, handler: FunctionNode, decorator: ast.Call, *, router: ast.Call
) -> Iterator[Problem]:
    if any(
        keyword_value(call, "http_statuses") is not None for call in (router, decorator)
    ):
        return
    for node in executed_nodes(handler.body):
        if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
            continue
        if module.resolve(node.exc.func) in {
            "fastapi.exceptions.HTTPException",
            "starlette.exceptions.HTTPException",
        }:
            yield module.problem(
                "errors/prefer-error-declaration",
                node.lineno,
                "Map business failures with raises= or document the HTTP status.",
            )
