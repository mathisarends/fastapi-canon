import ast
from collections.abc import Collection, Iterator, Sequence
from typing import NamedTuple

from .inventory import (
    APPLICATIONS,
    FEATURES,
    ROUTERS,
    Declaration,
    Module,
    Problem,
    loaded_names,
)
from .syntax import is_dotted

_ARGUMENTS = {
    "features": "feature",
    "routers": "router",
    "include": "router",
    "providers": "provider",
    "integrations": "model",
    "background": "background",
}
_SHARED_APPLICATION_KEYS = ("features", "background")
_KEYWORDS = {
    "feature": ("routers", "providers", "integrations"),
    "router": ("include",),
    "application": (*_SHARED_APPLICATION_KEYS, "routers"),
}
_ENTRIES = {"feature", "background"}
_TABLES = {
    "fastapi_canon.integrations.database.Tables",
    "fastapi_canon.integrations.database.database.Tables",
}
_TARGETS = {"feature": FEATURES, "router": ROUTERS, "application": APPLICATIONS}


class _Registration(NamedTuple):
    owner: str
    constructor: str
    call: ast.Call


class Registrations:
    def __init__(self, enabled: Collection[str]) -> None:
        self._enabled = enabled
        self._composition = any(code.startswith("composition/") for code in enabled)
        self._used: dict[str, set[str]] = {}
        self._uncertain: dict[str, set[str]] = {}
        self.incomplete: list[Problem] = []
        self._application = False

    def collect(self, modules: Sequence[Module]) -> None:
        kinds: set[str] = set()
        for module in modules:
            if module.feature:
                kinds.update(item.kind for item in module.declarations)
        for module in modules:
            self._collect(module, kinds)

    def _collect(self, module: Module, kinds: set[str]) -> None:
        if "mapping" in kinds and "errors/unused-error" in self._enabled:
            used = self._used.setdefault("mapping", set())
            used.update(module.reuse(loaded_names))
        if not self._composition:
            return
        keywords = _ARGUMENTS if module.feature else _KEYWORDS["application"]
        entries = not kinds.isdisjoint(_ENTRIES)
        syntax = module.source.syntax(module.name)
        if not entries and not syntax.contains("**", *keywords):
            return
        for item in module.reuse(_registrations):
            if entries or any(
                kw.arg is None or kw.arg in keywords for kw in item.call.keywords
            ):
                self._register(module, item)

    def _register(self, module: Module, item: _Registration) -> None:
        if item.owner == "application":
            self._application = True
            scope = ""
        elif not (scope := module.feature):
            return
        keywords = (
            _SHARED_APPLICATION_KEYS
            if item.constructor.endswith(".Application")
            else _KEYWORDS[item.owner]
        )
        for kw in item.call.keywords:
            if kw.arg is None:
                for key in keywords:
                    self._unknown(module, key, kw.lineno, scope=scope)
            elif kw.arg in keywords:
                kind = _ARGUMENTS[kw.arg]
                if reason := self._sequence(module, kw.value, kind):
                    self._unknown(module, kw.arg, kw.lineno, scope=scope, reason=reason)

    def _unknown(
        self,
        module: Module,
        key: str,
        line: int,
        *,
        scope: str,
        reason: str = "Use a list or tuple.",
    ) -> None:
        kind = _ARGUMENTS[key]
        if _code(kind) not in self._enabled:
            return
        self._uncertain.setdefault(scope, set()).add(kind)
        self.incomplete.append(
            module.problem(
                "incomplete",
                line,
                f"Cannot determine {key}= statically. {reason}",
            )
        )

    def _sequence(self, module: Module, value: ast.expr, kind: str) -> str | None:
        scope, node = module.source.value(value, module.name)
        if isinstance(node, ast.Constant) and node.value is None:
            return None
        if not isinstance(node, ast.Tuple | ast.List):
            return "Use a list or tuple."
        source = module.at(scope)
        for index, (owner, item) in enumerate(expanded(source, node.elts), start=1):
            if kind == "model":
                if not self._integration(owner, item):
                    return f"Cannot resolve integration {index}."
                continue
            target = item.func if isinstance(item, ast.Call) else item
            resolved = owner.resolve(target)
            if not resolved or (
                isinstance(item, ast.Call)
                and kind != "provider"
                and not any(
                    resolved in constructors for constructors in _TARGETS.values()
                )
            ):
                entry = f"entry {index}"
                if isinstance(item, ast.Call) and is_dotted(target):
                    entry = f"{ast.unparse(target)}(...)"
                if kind == "feature":
                    return f"Replace {entry} with a module-level Feature."
                return f"Cannot resolve {entry}."
            self._used.setdefault(kind, set()).add(resolved)
        return None

    def _integration(self, module: Module, item: ast.expr) -> bool:
        scope, part = module.source.value(item, module.name)
        if not isinstance(part, ast.Call):
            return False
        owner = module.at(scope)
        constructor = owner.resolve(part.func)
        if constructor not in _TABLES:
            return bool(constructor)
        for source, arg in expanded(owner, part.args):
            if not (model := source.resolve(arg)):
                return False
            self._used.setdefault("model", set()).add(model)
        return True

    def missing(self, module: Module) -> Iterator[Problem]:
        if not module.feature:
            return
        uncertain = self._uncertain.get("", set()) | self._uncertain.get(
            module.feature, set()
        )
        for item in module.declarations:
            kind = item.kind
            if kind != "mapping" and kind not in _ARGUMENTS.values():
                continue
            if kind in uncertain:
                continue
            if kind in _ENTRIES and not self._application:
                continue
            if kind == "model" and not _table(item):
                continue
            if f"{module.name}.{item.name}" not in self._used.get(kind, set()):
                yield module.problem(
                    _code(kind),
                    item.node.lineno,
                    f"No static reference found for {item.name!r}.",
                )


def _registrations(module: Module) -> Iterator[_Registration]:
    for call in module.source.syntax(module.name).facts.calls:
        constructor = module.resolve(call.func)
        for owner, names in _TARGETS.items():
            if constructor in names:
                yield _Registration(owner, constructor, call)


def expanded(
    module: Module,
    items: Sequence[ast.expr],
    *,
    seen: frozenset[ast.expr] = frozenset(),
) -> Iterator[tuple[Module, ast.expr]]:
    for item in items:
        if isinstance(item, ast.Starred):
            scope, node = module.source.value(item.value, module.name)
            if isinstance(node, ast.List | ast.Tuple) and node not in seen:
                owner = module.at(scope)
                yield from expanded(owner, node.elts, seen=seen | {node})
                continue
        yield module, item


def _table(item: Declaration) -> bool:
    if isinstance(item.node, ast.ClassDef):
        return any(
            kw.arg == "table"
            and isinstance(kw.value, ast.Constant)
            and kw.value.value is True
            for kw in item.node.keywords
        ) or any(
            isinstance(statement, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "__tablename__"
                for target in statement.targets
            )
            for statement in item.node.body
        )
    return isinstance(item.node, ast.Call)


def _code(kind: str) -> str:
    if kind == "mapping":
        return "errors/unused-error"
    role = "table" if kind == "model" else kind
    return f"composition/unregistered-{role}"
