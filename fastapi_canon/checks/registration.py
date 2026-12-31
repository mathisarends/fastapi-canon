import ast
from collections.abc import Collection, Iterator, Sequence

from .inventory import APPLICATIONS, FEATURES, ROUTERS, Declaration, Module, Problem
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


class Registrations:
    def __init__(self, enabled: Collection[str]) -> None:
        self._enabled = enabled
        self._used: dict[str, set[str]] = {}
        self._uncertain: dict[str, set[str]] = {}
        self.incomplete: list[Problem] = []
        self._application = False

    def collect(self, module: Module) -> None:
        for statement in module.body:
            for node in ast.walk(statement):
                if isinstance(node, ast.Call) and is_dotted(node.func):
                    self._call(module, node)
                if (
                    "errors/unused-error" in self._enabled
                    and isinstance(node, ast.Name | ast.Attribute)
                    and isinstance(node.ctx, ast.Load)
                ):
                    self._used.setdefault("mapping", set()).add(module.resolve(node))

    def _call(self, module: Module, node: ast.Call) -> None:
        constructor = module.resolve(node.func)
        for owner, names in _TARGETS.items():
            if constructor not in names:
                continue
            if owner == "application":
                self._application = True
                scope = ""
            elif not (scope := module.feature):
                continue
            keywords = (
                _SHARED_APPLICATION_KEYS
                if constructor.endswith(".Application")
                else _KEYWORDS[owner]
            )
            for kw in node.keywords:
                if kw.arg is None:
                    for key in keywords:
                        self._unknown(module, key, kw.lineno, scope=scope)
                elif kw.arg in keywords:
                    kind = _ARGUMENTS[kw.arg]
                    if not self._sequence(module, kw.value, kind):
                        self._unknown(module, kw.arg, kw.lineno, scope=scope)

    def _unknown(self, module: Module, key: str, line: int, *, scope: str) -> None:
        kind = _ARGUMENTS[key]
        if _code(kind) not in self._enabled:
            return
        self._uncertain.setdefault(scope, set()).add(kind)
        self.incomplete.append(
            module.problem(
                "incomplete",
                line,
                f"Cannot determine {key}= statically. Use a list or tuple.",
            )
        )

    def _sequence(self, module: Module, value: ast.expr, kind: str) -> bool:
        scope, node = module.source.value(value, module.name)
        if not isinstance(node, ast.Tuple | ast.List):
            return isinstance(node, ast.Constant) and node.value is None
        source = Module(scope, module.source, module.policy)
        for owner, item in _expanded(source, node.elts):
            if kind == "model":
                if not self._integration(owner, item):
                    return False
                continue
            target = item.func if isinstance(item, ast.Call) else item
            resolved = owner.resolve(target)
            if not resolved:
                return False
            if (
                isinstance(item, ast.Call)
                and kind != "provider"
                and not any(
                    resolved in constructors for constructors in _TARGETS.values()
                )
            ):
                return False
            self._used.setdefault(kind, set()).add(resolved)
        return True

    def _integration(self, module: Module, item: ast.expr) -> bool:
        scope, part = module.source.value(item, module.name)
        if not isinstance(part, ast.Call):
            return False
        owner = Module(scope, module.source, module.policy)
        constructor = owner.resolve(part.func)
        if constructor not in _TABLES:
            return bool(constructor)
        for source, arg in _expanded(owner, part.args):
            if not (model := source.resolve(arg)):
                return False
            self._used.setdefault("model", set()).add(model)
        return True

    def missing(
        self, module: Module, declarations: Sequence[Declaration]
    ) -> Iterator[Problem]:
        if not module.feature:
            return
        uncertain = self._uncertain.get("", set()) | self._uncertain.get(
            module.feature, set()
        )
        for item in declarations:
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


def _expanded(
    module: Module,
    items: Sequence[ast.expr],
    *,
    seen: frozenset[ast.expr] = frozenset(),
) -> Iterator[tuple[Module, ast.expr]]:
    for item in items:
        if isinstance(item, ast.Starred):
            scope, node = module.source.value(item.value, module.name)
            if isinstance(node, ast.List | ast.Tuple) and node not in seen:
                owner = Module(scope, module.source, module.policy)
                yield from _expanded(owner, node.elts, seen=seen | {node})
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
