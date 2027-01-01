import ast
from collections.abc import Iterator, Sequence

from .annotations import check_annotations
from .bodies import check_buffered_body
from .headers import check_response_headers
from .injection import check_dependencies, check_injection, check_providers
from .inventory import NATIVE, ROUTERS, Declaration, Module, Problem
from .responses import check_responses
from .syntax import HTTP_ROUTE_METHODS, FunctionNode, executed_nodes, keyword_value

_MCP = {"tool", "resource", "prompt"}
_OPERATIONS = (
    HTTP_ROUTE_METHODS
    | _MCP
    | {
        "websocket",
        "socket",
        "stream",
        "webrtc",
        "method",
    }
)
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
    for decorator, handler in _operations(module.body):
        yield from _operation(module, decorator, handler)


def _operations(
    body: Sequence[ast.stmt],
) -> Iterator[tuple[ast.Call, FunctionNode | None]]:
    for statement in body:
        match statement:
            case ast.FunctionDef() | ast.AsyncFunctionDef():
                for decorator in statement.decorator_list:
                    if isinstance(decorator, ast.Call):
                        yield decorator, statement
            case (
                ast.Expr(value=ast.Call() as call)
                | ast.Assign(value=ast.Call() as call)
                | ast.AnnAssign(value=ast.Call() as call)
            ):
                factory = call.func if isinstance(call.func, ast.Call) else call
                if (
                    isinstance(factory.func, ast.Attribute)
                    and factory.func.attr in _MCP
                ):
                    yield factory, None


def _operation(
    module: Module, decorator: ast.Call, handler: FunctionNode | None
) -> Iterator[Problem]:
    if (
        not isinstance(decorator.func, ast.Attribute)
        or decorator.func.attr not in _OPERATIONS
    ):
        return
    method = decorator.func.attr
    receiver = decorator.func.value
    binding_scope, owner = module.name, receiver
    if method in _MCP:
        binding_scope, owner = module.source.aliased(receiver, module.name)
        if not isinstance(owner, ast.Attribute) or owner.attr != "mcp":
            return
    if isinstance(owner, ast.Attribute) and owner.attr in {"ws", "sse", "mcp"}:
        owner = owner.value
    scope, router = module.source.value(owner, binding_scope)
    if (
        not isinstance(router, ast.Call)
        or module.source.resolve(router.func, scope) not in ROUTERS
    ):
        return
    if method in _MCP and not (isinstance(receiver, ast.Name) and receiver.id == "mcp"):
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
    yield from check_injection(module, handler)
    yield from check_dependencies(module, decorator)
    yield from _exceptions(module, handler, decorator, router=router)
    yield from _shared(
        module,
        decorator,
        parents=[(scope, router), *module.source.router_ancestors(router)[0]],
    )
    if method not in HTTP_ROUTE_METHODS:
        return
    yield from check_responses(
        module,
        handler,
        decorator,
        router=router,
        scope=scope,
        sse=isinstance(receiver, ast.Attribute) and receiver.attr == "sse",
    )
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
    operation = _literal(keyword_value(decorator, "operation_id"))
    if namespace and not operation and handler.name.endswith("_" + namespace):
        yield module.problem(
            "naming/handler-name",
            handler.lineno,
            f"{handler.name} repeats the namespace {namespace!r}. Pin published IDs.",
        )
    if operation and operation == _derived_id(handler, decorator, router):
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
    yield from check_buffered_body(module, handler, decorator, router=router)
    yield from check_response_headers(module, handler, decorator, router=router)


def _derived_id(handler: FunctionNode, decorator: ast.Call, router: ast.Call) -> str:
    if any(
        kw.arg in {None, "generate_unique_id_function"}
        for kw in (*router.keywords, *decorator.keywords)
    ):
        return ""
    name = _defaulted(keyword_value(decorator, "name"), handler.name)
    namespace = _defaulted(keyword_value(router, "namespace"), "")
    if not name or namespace is None:
        return ""
    return f"{namespace}.{name}" if namespace else name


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
