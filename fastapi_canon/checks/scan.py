import ast
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cached_property
from pathlib import Path
from typing import NamedTuple, cast

from .syntax import (
    assigned_names,
    imported_statements,
    is_dotted,
    mounts_router,
    walk_scopes,
)


class Facts(NamedTuple):
    imports: list[ast.Import | ast.ImportFrom]
    calls: list[ast.Call]
    loads: list[ast.Name | ast.Attribute]
    mounts: list[tuple[ast.Call, bool | None]]


class ParsedModule:
    def __init__(self, path: Path, text: str) -> None:
        self.text = text
        self.tree = ast.parse(text, filename=str(path))
        self.tree.body = list(imported_statements(self.tree.body))

    def contains(self, *tokens: str) -> bool:
        return not self.text.isascii() or any(token in self.text for token in tokens)

    @cached_property
    def exports(self) -> frozenset[str]:
        for node in reversed(self.tree.body):
            if not isinstance(node, ast.Assign | ast.AnnAssign):
                continue
            if "__all__" not in assigned_names(node, None):
                continue
            if isinstance(node.value, ast.List | ast.Tuple):
                return frozenset(
                    item.value
                    for item in node.value.elts
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                )
            break
        return frozenset()

    @cached_property
    def facts(self) -> Facts:
        facts = Facts([], [], [], [])
        for statement in self.tree.body:
            direct = (
                statement.value
                if isinstance(statement, ast.Expr | ast.Assign | ast.AnnAssign)
                else None
            )
            for node, owner in walk_scopes(statement):
                match node:
                    case ast.Call():
                        if mounts_router(node):
                            known = node is direct if owner is None else None
                            facts.mounts.append((node, known))
                        if is_dotted(node.func):
                            facts.calls.append(node)
                    case ast.Import() | ast.ImportFrom():
                        facts.imports.append(node)
                    case ast.Name(ctx=ast.Load()) | ast.Attribute(ctx=ast.Load()):
                        facts.loads.append(node)
        return facts


class _Result(NamedTuple):
    context: object
    value: object


class _Retained(NamedTuple):
    syntax: dict[Path, ParsedModule]
    results: dict[Hashable, _Result]


_retained: ContextVar[_Retained | None] = ContextVar("retained", default=None)


@contextmanager
def retain_syntax() -> Iterator[None]:
    token = _retained.set(_Retained({}, {}))
    try:
        yield
    finally:
        _retained.reset(token)


def parse_module(path: Path) -> ParsedModule:
    text = path.read_text("utf-8-sig")
    retained = _retained.get()
    if retained is None:
        return ParsedModule(path, text)
    cache = retained.syntax
    previous = cache.get(path)
    if previous is not None and previous.text == text:
        return previous
    parsed = ParsedModule(path, text)
    if len(cache) >= 4096 and path not in cache:
        cache.clear()
    cache[path] = parsed
    return parsed


def retained_result[T](key: Hashable, context: object, create: Callable[[], T]) -> T:
    retained = _retained.get()
    if retained is None:
        return create()
    result = retained.results.get(key)
    if result is None or result.context != context:
        result = retained.results[key] = _Result(context, create())
    return cast("T", result.value)
