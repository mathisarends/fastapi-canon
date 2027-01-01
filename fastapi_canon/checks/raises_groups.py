import ast
from collections.abc import Iterator, Sequence
from typing import NamedTuple

from .inventory import Module, Problem
from .operations import MCP_METHODS, RouterBinding, RouterOperations, references
from .syntax import HTTP_ROUTE_METHODS, FunctionNode, keyword_value


class RouterRaises(NamedTuple):
    routes: RouterOperations
    router: frozenset[str]


class _WrittenRaises(NamedTuple):
    module: Module
    handler: FunctionNode
    transport: str
    names: frozenset[str]
    text: str


def check_raises_groups(declared: Sequence[RouterRaises]) -> Iterator[Problem]:
    written: list[_WrittenRaises] = []
    for item in declared:
        raises = list(_written(item))
        yield from _repeated_groups(raises)
        written.extend(raises)
    yield from _repeated_transports(written)


def _repeated_groups(written: Sequence[_WrittenRaises]) -> Iterator[Problem]:
    groups: dict[frozenset[str], list[_WrittenRaises]] = {}
    for item in written:
        groups.setdefault(item.names, []).append(item)
    for first, *others in groups.values():
        handlers = {first.handler, *(item.handler for item in others)}
        if len(handlers) > 2:
            yield first.module.problem(
                "redundancy/raises-group",
                first.handler.lineno,
                f"{len(handlers)} handlers declare {first.text}. "
                "Bind them once as a named tuple.",
            )


def _repeated_transports(written: Sequence[_WrittenRaises]) -> Iterator[Problem]:
    groups: dict[tuple[FunctionNode, frozenset[str]], list[_WrittenRaises]] = {}
    for item in written:
        groups.setdefault((item.handler, item.names), []).append(item)
    for (handler, _), items in groups.items():
        transports = {item.transport for item in items}
        if len(transports) > 1:
            yield items[0].module.problem(
                "redundancy/transport-raises",
                handler.lineno,
                f"Bind {items[0].text} to a tuple such as "
                f"_{handler.name.strip('_').upper()}_ERRORS and use it for "
                f"{' and '.join(sorted(transports))}.",
            )


def _written(declared: RouterRaises) -> Iterator[_WrittenRaises]:
    for module, handler, call, binding in declared.routes.operations:
        raises = keyword_value(call, "raises")
        if handler is None or not isinstance(raises, ast.List | ast.Tuple):
            continue
        entries = [
            item for item in raises.elts if module.resolve(item) not in declared.router
        ]
        names = frozenset(references(module, call, "raises"))
        repeated = names - declared.router
        if "" not in names and min(len(entries), len(repeated)) > 1:
            text = ", ".join(map(ast.unparse, entries))
            yield _WrittenRaises(module, handler, _transport(binding), repeated, text)


def _transport(binding: RouterBinding) -> str:
    if binding.method in MCP_METHODS:
        return "MCP"
    if binding.method == "webrtc":
        return "WebRTC"
    if binding.method not in HTTP_ROUTE_METHODS:
        return "WebSocket"
    receiver = binding.receiver
    return (
        "SSE"
        if isinstance(receiver, ast.Attribute) and receiver.attr == "sse"
        else "HTTP"
    )
