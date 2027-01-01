import ast
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import NamedTuple

from .inventory import ROUTERS, Declaration, Module
from .registration import expanded
from .syntax import HTTP_ROUTE_METHODS, FunctionNode, is_dotted, keyword_value

MCP_METHODS = frozenset({"tool", "resource", "prompt"})
_METHODS = (
    HTTP_ROUTE_METHODS
    | MCP_METHODS
    | {"websocket", "socket", "stream", "webrtc", "method"}
)


class RouterBinding(NamedTuple):
    scope: str
    router: ast.Call
    owner: ast.expr
    owner_scope: str
    method: str
    receiver: ast.expr


class Operation(NamedTuple):
    module: Module
    handler: FunctionNode | None
    call: ast.Call
    binding: RouterBinding


class _DeclaredRouter(NamedTuple):
    name: str
    module: Module
    call: ast.Call


@dataclass(frozen=True, slots=True)
class RouterOperations:
    module: Module
    router: ast.Call
    operations: tuple[Operation, ...]
    complete: bool


def router_operations(
    modules: Sequence[Module], declarations: Mapping[str, Sequence[Declaration]]
) -> Iterator[RouterOperations]:
    routers: list[_DeclaredRouter] = []
    for module in modules:
        routers.extend(_routers(module, declarations[module.name]))
    if not routers:
        return
    operations: dict[ast.Call, list[Operation]] = {}
    unknown: set[str] = set()
    for module in modules:
        known = set(_listed_routers(module))
        for call, handler in declared_operations(module.body):
            if binding := bound_router(module, call):
                operations.setdefault(binding.router, []).append(
                    Operation(module, handler, call, binding)
                )
                known.update(ast.walk(call.func))
        for node in module.source.syntax(module.name).facts.loads:
            if node not in known:
                name = module.resolve(node)
                unknown.update((name, name.rpartition(".")[0]))
    bindings = Counter(router.name for router in routers)
    for name, module, router in routers:
        yield RouterOperations(
            module,
            router,
            tuple(operations.get(router, ())),
            complete=name not in unknown
            and bindings[name] == 1
            and all(item.arg not in {None, "include"} for item in router.keywords),
        )


def declared_operations(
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
                    and factory.func.attr in _METHODS
                ):
                    yield factory, None


def bound_router(module: Module, call: ast.Call) -> RouterBinding | None:
    if not isinstance(call.func, ast.Attribute) or call.func.attr not in _METHODS:
        return None
    method, receiver = call.func.attr, call.func.value
    owner_scope, owner = module.name, receiver
    if method in MCP_METHODS:
        owner_scope, owner = module.source.aliased(owner, module.name)
        if not isinstance(owner, ast.Attribute) or owner.attr != "mcp":
            return None
    if isinstance(owner, ast.Attribute) and owner.attr in {"ws", "sse", "mcp"}:
        owner = owner.value
    scope, router = module.source.value(owner, owner_scope)
    if (
        not isinstance(router, ast.Call)
        or module.source.resolve(router.func, scope) not in ROUTERS
    ):
        return None
    return RouterBinding(scope, router, owner, owner_scope, method, receiver)


def references(module: Module, call: ast.Call, key: str) -> Iterator[str]:
    if any(item.arg is None for item in call.keywords):
        yield ""
    value = keyword_value(call, key)
    if value is None:
        return
    scope, sequence = module.source.value(value, module.name)
    if isinstance(sequence, ast.List | ast.Tuple):
        for owner, item in expanded(replace(module, name=scope), sequence.elts):
            yield owner.resolve(item)
    else:
        yield module.resolve(value) if key == "requires" else ""


def _routers(
    module: Module, declarations: Sequence[Declaration]
) -> Iterator[_DeclaredRouter]:
    for item in declarations:
        if (
            item.kind == "router"
            and isinstance(item.node, ast.Call)
            and module.resolve(item.node.func) in ROUTERS
        ):
            yield _DeclaredRouter(f"{module.name}.{item.name}", module, item.node)


def _listed_routers(module: Module) -> Iterator[ast.AST]:
    for statement in module.body:
        match statement:
            case (
                ast.Assign(targets=[ast.Name()], value=ast.expr() as value)
                | ast.AnnAssign(target=ast.Name(), value=ast.expr() as value)
            ):
                yield from _listed(value)
    for call, _ in module.source.syntax(module.name).facts.mounts:
        for item in call.keywords:
            if item.arg in {"routers", "include", "router"}:
                yield from _listed(item.value)
        if isinstance(call.func, ast.Attribute) and call.func.attr == "include_router":
            for argument in call.args[:1]:
                yield from _listed(argument)


def _listed(node: ast.expr) -> Iterator[ast.AST]:
    match node:
        case ast.List(elts=items) | ast.Tuple(elts=items):
            for item in items:
                yield from _listed(item)
        case ast.Starred(value=value):
            yield from _listed(value)
        case _ if is_dotted(node):
            yield from ast.walk(node)
