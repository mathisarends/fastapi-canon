import ast
from collections.abc import Iterable, Iterator
from dataclasses import replace
from typing import Self

from .dependencies import HandlerDependency
from .inventory import Module, Problem
from .syntax import FunctionNode, assigned_names


class _Bindings:
    def __init__(
        self, names: dict[str, HandlerDependency | str], guard: str = ""
    ) -> None:
        self.names = names
        self.guard = guard

    def branch(self, condition: str = "") -> Self:
        return type(self)(self.names.copy(), condition or self.guard)

    def operation(self, func: ast.expr) -> str:
        receiver = func.value if isinstance(func, ast.Attribute) else func
        if isinstance(receiver, ast.Name):
            item = self.names.get(receiver.id)
            if isinstance(item, HandlerDependency) and not item.scoped:
                return ast.unparse(func)
        return ""

    def open(self, item: ast.withitem) -> None:
        if not isinstance(item.optional_vars, ast.Name):
            return
        alias = item.optional_vars.id
        match item.context_expr:
            case ast.Call(func=ast.Attribute(value=ast.Name(id=name), attr="open")):
                bound = self.names.get(name)
                if isinstance(bound, HandlerDependency) and bound.scoped:
                    self.names[alias] = replace(bound, scoped=False)
                    return
        self.names.pop(alias, None)


def check_orchestration(
    module: Module, handler: FunctionNode, items: tuple[HandlerDependency, ...]
) -> Iterator[Problem]:
    names: dict[str, HandlerDependency | str] = {
        item.parameter.arg: item for item in items if not item.repository
    }
    if names:
        flow = _CallFlow(module, handler.name)
        flow.scan(handler.body, _Bindings(names))
        yield from flow.problems


class _CallFlow:
    def __init__(self, module: Module, handler: str) -> None:
        self.module = module
        self.handler = handler
        self.problems: list[Problem] = []

    def scan(self, nodes: Iterable[ast.AST], bindings: _Bindings) -> str:
        first = ""
        for node in nodes:
            source = self._visit(node, bindings)
            if not first:
                first = source
        return first

    def _visit(self, node: ast.AST, bindings: _Bindings) -> str:
        match node:
            case ast.Name():
                value = bindings.names.get(node.id)
                return value if isinstance(value, str) else ""
            case ast.Call():
                return self._call(node, bindings)
            case ast.IfExp():
                condition = self._visit(node.test, bindings)
                return self.scan((node.body, node.orelse), bindings.branch(condition))
            case ast.BoolOp():
                return self._short_circuit(node, bindings)
            case ast.stmt():
                self._statement(node, bindings)
            case ast.Lambda() | ast.GeneratorExp():
                pass
            case _:
                return self.scan(ast.iter_child_nodes(node), bindings)
        return ""

    def _call(self, node: ast.Call, bindings: _Bindings) -> str:
        target = bindings.operation(node.func)
        source = self.scan(ast.iter_child_nodes(node), bindings)
        if not target:
            return source
        if origin := source or bindings.guard:
            problem = self.module.problem(
                "routing/service-orchestration",
                node.lineno,
                f"{self.handler} calls {target} based on the result of {origin}. "
                "Consider moving this workflow into one application use case.",
            )
            self.problems.append(problem)
        return target

    def _short_circuit(self, node: ast.BoolOp, bindings: _Bindings) -> str:
        source = ""
        for value in node.values:
            origin = self._visit(value, bindings.branch(source))
            source = source or origin
        return source

    def _statement(self, node: ast.stmt, bindings: _Bindings) -> None:
        match node:
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                bindings.names.pop(node.name, None)
            case ast.Assign() | ast.AnnAssign():
                self._assign(node, bindings)
            case ast.If() | ast.While():
                self._branches(node, bindings)
            case ast.Match():
                self._match(node, bindings)
            case ast.With() | ast.AsyncWith():
                for item in node.items:
                    self._visit(item.context_expr, bindings)
                    bindings.open(item)
                self.scan(node.body, bindings)
            case ast.For() | ast.AsyncFor():
                self._loop(node, bindings)
            case _:
                self.scan(ast.iter_child_nodes(node), bindings.branch())

    def _assign(self, node: ast.Assign | ast.AnnAssign, bindings: _Bindings) -> None:
        value = node.value
        if value is None:
            return
        source: HandlerDependency | str
        if isinstance(value, ast.Name):
            source = bindings.names.get(value.id, "")
        else:
            source = self._visit(value, bindings)
        for name in assigned_names(node, None):
            bindings.names[name] = source

    def _loop(self, node: ast.For | ast.AsyncFor, bindings: _Bindings) -> None:
        source = self._visit(node.iter, bindings)
        local = bindings.branch()
        if isinstance(node.target, ast.Name):
            local.names[node.target.id] = source
        self.scan(node.body, local)
        self.scan(node.orelse, bindings.branch())

    def _match(self, node: ast.Match, bindings: _Bindings) -> None:
        source = self._visit(node.subject, bindings)
        for case in node.cases:
            branch = bindings.branch(source)
            if case.guard:
                condition = self._visit(case.guard, branch)
                branch.guard = condition or branch.guard
            self.scan(case.body, branch)

    def _branches(self, node: ast.If | ast.While, bindings: _Bindings) -> None:
        condition = self._visit(node.test, bindings)
        left = bindings.branch(condition)
        right = bindings.branch(condition)
        self.scan(node.body, left)
        self.scan(node.orelse, right)
        if isinstance(node, ast.If) and isinstance(
            node.body[-1], ast.Return | ast.Raise
        ):
            bindings.names = right.names
            bindings.guard = right.guard
        else:
            bindings.names = {
                name: value
                for name, value in left.names.items()
                if right.names.get(name) == value
            }
