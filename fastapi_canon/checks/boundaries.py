import ast
from collections.abc import Iterator, Sequence
from graphlib import CycleError, TopologicalSorter
from importlib.util import resolve_name
from typing import NamedTuple

from .inventory import Module, Problem, feature_of, layer_of

_ALLOWED = {
    "domain": {"domain"},
    "application": {"domain", "application"},
    "presentation": {"domain", "application", "presentation"},
    "infrastructure": {"domain", "application", "infrastructure"},
}
_FRAMEWORKS = {
    "fastapi",
    "starlette",
    "fastapi_canon",
    "sqlalchemy",
    "sqlmodel",
    "dishka",
}


class _Import(NamedTuple):
    target: str
    resolved: str


def check_imports(modules: Sequence[Module]) -> Iterator[Problem]:
    graph: dict[str, dict[str, int]] = {}
    indexed = {module.name: module for module in modules}
    for module in modules:
        if not module.feature:
            continue
        edges = graph.setdefault(module.name, {})
        for statement in module.body:
            for node in ast.walk(statement):
                if not isinstance(node, ast.Import | ast.ImportFrom):
                    continue
                for target, imported in _targets(module, node):
                    owner = _owner(imported, indexed)
                    if owner and owner != module.name:
                        edges[owner] = node.lineno
                    yield from _dependency(module, target, imported, line=node.lineno)
    yield from _cycles(graph, indexed)


def _targets(module: Module, node: ast.Import | ast.ImportFrom) -> Iterator[_Import]:
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield _Import(alias.name, alias.name)
        return
    package = (
        module.name
        if module.path.name == "__init__.py"
        else module.name.rpartition(".")[0]
    )
    target = resolve_name("." * node.level + (node.module or ""), package)
    resolved = module.source.imports(node, module.name)
    for alias in node.names:
        name = f"{target}.{alias.name}"
        direct = name if name in module.source.paths else target
        yield _Import(direct, resolved.get(alias.asname or alias.name, target))


def _owner(name: str, modules: dict[str, Module]) -> str:
    while name and name not in modules:
        name = name.rpartition(".")[0]
    return name


def _dependency(
    module: Module, target: str, imported: str, *, line: int
) -> Iterator[Problem]:
    feature = feature_of(target, module.policy)
    if (
        feature
        and feature != module.feature
        and (
            module.policy.features
            or feature.rpartition(".")[0] == module.feature.rpartition(".")[0]
        )
    ):
        if target != feature or imported.startswith(feature + "._"):
            yield module.problem(
                "architecture/cross-feature-import",
                line,
                f"Import a public export of {feature} instead of {target}.",
            )
        return
    if not module.layer:
        return
    for name in dict.fromkeys((target, imported)):
        violation = _violation(module, name)
        if violation:
            yield module.problem(
                "architecture/" + violation, line, f"{module.layer} imports {name}."
            )
            return


def _violation(module: Module, name: str) -> str:
    if (
        module.layer in {"domain", "application"}
        and name.partition(".")[0] in _FRAMEWORKS
    ):
        return "framework-import"
    feature = feature_of(name, module.policy)
    if feature:
        parts = name.removeprefix(feature + ".").split(".")
        if parts[0] == "feature":
            return "composition-import"
    else:
        app = module.feature.rpartition(".")[0].rpartition(".")[0]
        if app and not name.startswith(app + "."):
            return ""
        parts = name.removeprefix(app + ".").split(".")
        if parts[0] == "main":
            return "composition-import"
    layer = layer_of(tuple(parts), module.policy)
    if layer and layer not in _ALLOWED[module.layer]:
        return "layer-import"
    return ""


def _cycles(
    graph: dict[str, dict[str, int]], modules: dict[str, Module]
) -> Iterator[Problem]:
    while True:
        try:
            sorter = TopologicalSorter(graph)
            sorter.prepare()
        except CycleError as error:
            chain = error.args[1]
            first = chain[0]
            line = graph[first].pop(chain[-2])
            yield modules[first].problem(
                "architecture/layer-cycle",
                line,
                "Import cycle: " + " -> ".join(reversed(chain)),
            )
        else:
            return
