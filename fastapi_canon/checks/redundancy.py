import ast
from collections.abc import Iterator, Sequence

from .inventory import Module, Problem
from .operations import (
    MCP_METHODS,
    Operation,
    RouterOperations,
    references,
    router_operations,
)
from .raises_groups import RouterRaises, check_raises_groups
from .syntax import HTTP_ROUTE_METHODS, keyword_value


def check_routers(modules: Sequence[Module]) -> Iterator[Problem]:
    declared: list[RouterRaises] = []
    for routes in router_operations(modules):
        shared = _shared_raises(routes)
        declared.append(
            RouterRaises(routes, shared | (_inherited_raises(routes) - {""}))
        )
        if shared:
            yield routes.module.problem(
                "redundancy/shared-raises",
                routes.router.lineno,
                f"Every operation declares {', '.join(sorted(shared))}. "
                "Move it to the router's raises=.",
            )
        if prefix := _extended_prefix(routes):
            yield routes.module.problem(
                "redundancy/path-prefix",
                routes.router.lineno,
                f"Set prefix={prefix!r} on the router and drop the shared part "
                "from each path.",
            )
    yield from check_raises_groups(declared)


def _shared_raises(routes: RouterOperations) -> frozenset[str]:
    routed = {
        operation.handler
        for operation in routes.operations
        if operation.handler and operation.binding.method in HTTP_ROUTE_METHODS
    }
    declared = [
        frozenset(references(operation.module, operation.call, "raises"))
        for operation in routes.operations
        if operation.binding.method != "websocket"
        and (
            operation.binding.method not in MCP_METHODS
            or operation.handler not in routed
        )
    ]
    if len(declared) < 2 or not _movable(routes):
        return frozenset()
    inherited = _inherited_raises(routes)
    if any("" in names for names in (*declared, inherited)):
        return frozenset()
    return declared[0].intersection(*declared[1:]) - inherited


def _extended_prefix(routes: RouterOperations) -> str:
    declared = keyword_value(routes.router, "prefix")
    current = "" if declared is None else _text(declared)
    paths = [_segments(item) for item in routes.operations if _has_path(item)]
    if current is None or len(paths) < 3 or not _movable(routes):
        return ""
    shared = ""
    for first, *others in zip(*paths, strict=False):
        if not first or any(other != first for other in others):
            break
        shared += f"/{first}"
    return shared and current + shared


def _inherited_raises(routes: RouterOperations) -> frozenset[str]:
    module, router = routes.module, routes.router
    names = set(references(module, router, "raises"))
    for scope, parent in module.source.router_ancestors(router)[0]:
        names.update(references(module.at(scope), parent, "raises"))
    return frozenset(names)


def _movable(routes: RouterOperations) -> bool:
    return routes.complete and keyword_value(routes.router, "websocket") is None


def _has_path(operation: Operation) -> bool:
    method, receiver = operation.binding.method, operation.binding.receiver
    if method == "stream":
        return not (isinstance(receiver, ast.Attribute) and receiver.attr == "ws")
    return method in HTTP_ROUTE_METHODS | {"socket", "webrtc", "websocket"}


def _segments(operation: Operation) -> list[str]:
    call = operation.call
    path = _text(call.args[0] if call.args else keyword_value(call, "path"))
    segments = [] if path is None else path.split("/")[1:]
    return segments[:-1] if operation.binding.method == "webrtc" else segments


def _text(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None
