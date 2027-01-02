import ast
from collections.abc import Iterator

from .annotations import check_annotations
from .bodies import check_buffered_body
from .dependencies import check_handler_dependencies, dependencies
from .headers import check_response_headers
from .injection import check_dependencies, check_injection, check_providers
from .inventory import NATIVE, ROUTERS, Module, Problem
from .operations import (
    MCP_METHODS,
    BoundOperation,
    bound_operations,
    entry_points,
    references,
    router_binding,
)
from .orchestration import check_orchestration
from .responses import check_response_class, check_return_model
from .syntax import HTTP_ROUTE_METHODS, FunctionNode, executed_nodes, keyword_value
from .unknown_fields import check_unknown_fields

_RESPONSES = {
    "fastapi.Response",
    "fastapi.responses.Response",
    "starlette.responses.Response",
}
_STATUS = {"fastapi.status.HTTP_204_NO_CONTENT", "starlette.status.HTTP_204_NO_CONTENT"}
_NATIVE_REGISTRATIONS = {"add_api_route": "get", "add_api_websocket_route": "websocket"}


def check_handlers(module: Module) -> Iterator[Problem]:
    routers = [
        item.node
        for item in module.declarations
        if item.kind == "router" and isinstance(item.node, ast.Call)
    ]
    if routers:
        for declaration in module.declarations:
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
    yield from check_providers(module)
    yield from _registrations(module)
    for handler in entry_points(module):
        yield from check_injection(module, handler)
        items = tuple(dependencies(module, handler))
        yield from check_handler_dependencies(module, handler, items)
        yield from check_orchestration(module, handler, items)
    for operation in module.reuse(bound_operations):
        yield from _operation(module, operation)


def check_mounted_handlers(module: Module) -> Iterator[Problem]:
    for handler, decorator, binding in module.reuse(bound_operations):
        if handler is None:
            continue
        parents, _ = module.source.router_ancestors(binding.router)
        yield from _shared(
            module, decorator, parents=[(binding.scope, binding.router), *parents]
        )
        if binding.method in HTTP_ROUTE_METHODS:
            yield from check_response_class(module, handler, decorator, binding=binding)
            yield from _operation_id(module, handler, decorator, router=binding.router)


def _registrations(module: Module) -> Iterator[Problem]:
    parsed = module.source.syntax(module.name)
    if not parsed.contains(")(", *_NATIVE_REGISTRATIONS):
        return
    for call, _ in parsed.calls_and_functions:
        if not isinstance(call, ast.Call):
            continue
        match call.func:
            case ast.Call(func=ast.Attribute() as target) as factory if router_binding(
                module, factory
            ):
                decorator = f"{ast.unparse(target)}(...)"
            case ast.Attribute(value=owner, attr=method) if (
                method in _NATIVE_REGISTRATIONS and _declares_router(module, owner)
            ):
                decorator = (
                    f"{ast.unparse(owner)}.{_NATIVE_REGISTRATIONS[method]}(path)"
                )
            case _:
                continue
        yield module.problem(
            "routing/prefer-decorator",
            call.lineno,
            f"Put @{decorator} above the handler.",
        )


def _declares_router(module: Module, owner: ast.expr) -> bool:
    scope, router = module.source.value(owner, module.name)
    return (
        isinstance(router, ast.Call)
        and module.source.resolve(router.func, scope) in ROUTERS
    )


def _operation(module: Module, operation: BoundOperation) -> Iterator[Problem]:
    handler, decorator, binding = operation
    _, router, owner, binding_scope, method, receiver = binding
    if method in MCP_METHODS and not (
        isinstance(receiver, ast.Name) and receiver.id == "mcp"
    ):
        repair = (
            f"Bind mcp = {ast.unparse(owner)}.mcp"
            if binding_scope == module.name
            else "Import the MCP routes as mcp"
        )
        yield module.problem(
            "routing/mcp-binding",
            decorator.lineno,
            f"{repair} and use mcp.{method}(...).",
        )
    if handler is None:
        return
    yield from check_annotations(module, handler)
    yield from check_dependencies(module, decorator)
    yield from _exceptions(module, handler, decorator, router=router)
    if method not in HTTP_ROUTE_METHODS:
        return
    yield from check_return_model(module, handler, decorator, binding=binding)
    yield from check_unknown_fields(module, handler)
    if not any(kw.arg is None for kw in decorator.keywords):
        yield from _http(module, handler, decorator, router=router)


def _shared(
    module: Module, decorator: ast.Call, *, parents: list[tuple[str, ast.Call]]
) -> Iterator[Problem]:
    for key, kind in (("requires", "gate"), ("raises", "error")):
        repeated = _symbols(module, decorator, key)
        if not repeated:
            continue
        for scope, router in parents:
            inherited = _symbols(module.at(scope), router, key)
            for name in sorted(repeated & inherited):
                yield module.problem(
                    f"redundancy/{kind}",
                    decorator.lineno,
                    f"{name} already appears in the router's {key}=.",
                )
            repeated.difference_update(inherited)


def _symbols(module: Module, call: ast.Call, key: str) -> set[str]:
    return {name for name in references(module, call, key) if name}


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
    operation = _literal(keyword_value(decorator, "operation_id"))
    if namespace and not operation and handler.name.endswith("_" + namespace):
        yield module.problem(
            "naming/handler-name",
            handler.lineno,
            f"{handler.name} repeats the namespace {namespace!r}. Pin published IDs.",
        )
    if _empty(module, handler, decorator, router=router):
        yield module.problem(
            "routing/prefer-empty-response",
            handler.lineno,
            "Use response=CanonResponse.empty() and return None.",
        )
    yield from check_buffered_body(module, handler, decorator, router=router)
    yield from check_response_headers(module, handler, decorator, router=router)


def _operation_id(
    module: Module, handler: FunctionNode, decorator: ast.Call, *, router: ast.Call
) -> Iterator[Problem]:
    operation = _literal(keyword_value(decorator, "operation_id"))
    if operation and operation == _derived_id(
        module, handler, decorator, router=router
    ):
        yield module.problem(
            "redundancy/operation-id",
            decorator.lineno,
            f"The derived operation ID is already {operation}.",
        )


def _derived_id(
    module: Module, handler: FunctionNode, decorator: ast.Call, *, router: ast.Call
) -> str:
    if any(
        kw.arg in {None, "generate_unique_id_function"}
        for kw in (*router.keywords, *decorator.keywords)
    ):
        return ""
    name = _defaulted(keyword_value(decorator, "name"), handler.name)
    namespace = _defaulted(keyword_value(router, "namespace"), "")
    inherited = module.source.inherited_namespace(router)
    if not name or namespace is None or inherited is None:
        return ""
    return ".".join(part for part in (inherited, namespace, name) if part)


def _defaulted(node: ast.expr | None, default: str) -> str | None:
    if node is None or (isinstance(node, ast.Constant) and node.value is None):
        return default
    return _literal(node) or None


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
                "Use raises= for business errors or http_statuses= for normalized "
                "HTTP exceptions. FastAPI's responses= does not satisfy this rule.",
            )
