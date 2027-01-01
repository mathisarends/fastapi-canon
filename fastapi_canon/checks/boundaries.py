import ast
from collections.abc import Collection, Iterator, Sequence
from graphlib import CycleError, TopologicalSorter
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
    member: str = ""


class _Dependency(NamedTuple):
    module: str
    line: int
    problems: tuple[Problem, ...]


def check_imports(modules: Sequence[Module]) -> Iterator[Problem]:
    graph: dict[str, dict[str, int]] = {}
    indexed = {module.name: module for module in modules}
    for module in modules:
        if not module.feature:
            continue
        edges = graph.setdefault(module.name, {})
        for dependency in module.reuse(_dependencies):
            if dependency.module not in {"", module.name}:
                edges[dependency.module] = dependency.line
            yield from dependency.problems
    yield from _cycles(graph, indexed)


def _dependencies(module: Module) -> Iterator[_Dependency]:
    for node in module.source.syntax(module.name).facts.imports:
        for item in _targets(module, node):
            owner = _owner(item.resolved, module.source.paths)
            problems = tuple(_violations(module, item, line=node.lineno))
            yield _Dependency(owner, node.lineno, problems)


def _targets(module: Module, node: ast.Import | ast.ImportFrom) -> Iterator[_Import]:
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield _Import(alias.name, alias.name)
        return
    target = module.imported_package(node)
    resolved = module.source.imports(node, module.name)
    for alias in node.names:
        name = f"{target}.{alias.name}"
        origin = resolved.get(alias.asname or alias.name, target)
        if origin == name and (
            name in module.source.paths or feature_of(name, module.policy) == name
        ):
            yield _Import(name, origin)
        else:
            yield _Import(target, origin, alias.name)


def _owner(name: str, modules: Collection[str]) -> str:
    while name and name not in modules:
        name = name.rpartition(".")[0]
    return name


def _violations(module: Module, item: _Import, *, line: int) -> Iterator[Problem]:
    feature = feature_of(item.target, module.policy)
    if (
        feature
        and feature != module.feature
        and (
            module.policy.features
            or feature.rpartition(".")[0] == module.feature.rpartition(".")[0]
        )
    ):
        message = _private_import(module, item, feature)
        if message:
            yield module.problem("architecture/cross-feature-import", line, message)
    if not module.layer:
        return
    for name in dict.fromkeys((item.target, item.resolved)):
        violation = _violation(module, name)
        if violation:
            yield module.problem(
                "architecture/" + violation, line, f"{module.layer} imports {name}."
            )
            return


def _private_import(module: Module, item: _Import, feature: str) -> str:
    layers = module.policy.layers
    public = (layers["domain"], layers["application"], layers["presentation"])
    path = item.resolved if item.target == feature else item.target
    folder = path.removeprefix(feature + ".").partition(".")[0]
    package = f"{feature}.{folder}"
    if folder not in public or not item.member or item.member == "*":
        return (
            f"Import a name listed in __all__ from {feature}'s "
            f"{public[0]}, {public[1]} or {public[2]} package."
        )
    if item.resolved in module.source.paths or item.resolved.startswith(
        f"{feature}.{layers['infrastructure']}."
    ):
        return f"Keep {item.resolved} private to {feature}."
    if item.member not in module.exports(package):
        return (
            f"{item.member} is private. Re-export it from {package} "
            "and list it in __all__ to share it."
        )
    if item.target != package:
        return f"Import {item.member} from {package} instead of {item.target}."
    return ""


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
