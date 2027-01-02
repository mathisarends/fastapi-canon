import ast
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from .inventory import BACKGROUNDS, GATES, ROUTERS, Module, loaded_names
from .registration import expanded
from .syntax import HTTP_ROUTE_METHODS, FunctionNode, is_dotted, keyword_value

MCP_METHODS = frozenset({"tool", "resource", "prompt"})
_JOBS = frozenset({"consume", "every", "listener", "on"})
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

    @property
    def sse(self) -> bool:
        return isinstance(self.receiver, ast.Attribute) and self.receiver.attr == "sse"


class BoundOperation(NamedTuple):
    handler: FunctionNode | None
    call: ast.Call
    binding: RouterBinding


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


def router_operations(modules: Sequence[Module]) -> Iterator[RouterOperations]:
    routers: list[_DeclaredRouter] = []
    for module in modules:
        routers.extend(_routers(module))
    if not routers:
        return
    operations: dict[ast.Call, list[Operation]] = {}
    unknown: set[str] = set()
    for module in modules:
        for item in module.reuse(bound_operations):
            operations.setdefault(item.binding.router, []).append(
                Operation(module, *item)
            )
        unknown.update(module.reuse(_unlisted_names))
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


def bound_operations(module: Module) -> Iterator[BoundOperation]:
    for call, handler in _declared_operations(module.body):
        if binding := router_binding(module, call):
            yield BoundOperation(handler, call, binding)


def entry_points(module: Module) -> Iterator[FunctionNode]:
    routed = {item.handler for item in module.reuse(bound_operations)}
    for node in module.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and (
            node in routed or any(_standalone(module, d) for d in node.decorator_list)
        ):
            yield node


def _standalone(module: Module, decorator: ast.expr) -> bool:
    if not isinstance(decorator, ast.Call):
        return False
    target = decorator.func
    if isinstance(target, ast.Attribute) and target.attr in _JOBS:
        scope, owner = module.source.value(target.value, module.name)
        return (
            isinstance(owner, ast.Call)
            and module.source.resolve(owner.func, scope) in BACKGROUNDS
        )
    return module.resolve(target) in GATES


def _declared_operations(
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


def router_binding(module: Module, call: ast.Call) -> RouterBinding | None:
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
        for owner, item in expanded(module.at(scope), sequence.elts):
            yield owner.resolve(item)
    else:
        yield module.resolve(value) if key == "requires" else ""


def _routers(module: Module) -> Iterator[_DeclaredRouter]:
    for item in module.declarations:
        if (
            item.kind == "router"
            and isinstance(item.node, ast.Call)
            and module.resolve(item.node.func) in ROUTERS
        ):
            yield _DeclaredRouter(f"{module.name}.{item.name}", module, item.node)


def _unlisted_names(module: Module) -> Iterator[str]:
    known = set(_listed_routers(module))
    for item in module.reuse(bound_operations):
        known.update(ast.walk(item.call.func))
    loads = module.source.syntax(module.name).facts.loads
    for node, name in zip(loads, module.reuse(loaded_names), strict=True):
        if node not in known:
            yield from (name, name.rpartition(".")[0])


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
