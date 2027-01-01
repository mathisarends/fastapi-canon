import ast
from collections.abc import Collection, Iterator, Sequence
from graphlib import CycleError, TopologicalSorter
from typing import NamedTuple

from .inventory import Module, Problem, feature_of, in_platform, layer_of
from .policy import LAYERS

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


def _violations(module: Module, item: _Import, *, line: int) -> Iterator[Problem]:
    policy = module.policy
    feature = feature_of(item.target, policy)
    if feature and feature != module.feature and _same_application(module, feature):
        if in_platform(module.feature, policy) and not in_platform(feature, policy):
            yield module.problem(
                "architecture/platform-import",
                line,
                f"Platform slice imports {item.target}.",
            )
        else:
            message = _private_import(module, item, feature)
            if message:
                yield module.problem("architecture/cross-feature-import", line, message)
    owner = _unsliced(module, item)
    if owner:
        yield module.problem(
            "architecture/unsliced-import", line, f"{owner} belongs to no slice."
        )
    if not module.layer:
        return
    for name in dict.fromkeys((item.target, item.resolved)):
        violation = _violation(module, name)
        if violation:
            yield module.problem(
                "architecture/" + violation, line, f"{module.layer} imports {name}."
            )
            return


def _unsliced(module: Module, item: _Import) -> str:
    policy = module.policy
    root = module.feature.rpartition(".")[0]
    application = root.rpartition(".")[0]
    if not application:
        return ""
    roots = (root, *policy.features, *policy.platform)
    for name in dict.fromkeys((item.target, item.resolved)):
        if not name.startswith(application + ".") or feature_of(name, policy):
            continue
        owner = _owner(name, module.source.paths)
        local = owner.removeprefix(application + ".")
        if (
            local != owner
            and local.partition(".")[0] != "main"
            and not any(f"{slices}.".startswith(f"{owner}.") for slices in roots)
        ):
            return owner
    return ""


def _owner(name: str, modules: Collection[str]) -> str:
    while name and name not in modules:
        name = name.rpartition(".")[0]
    return name


def _same_application(module: Module, feature: str) -> bool:
    policy = module.policy
    if policy.features or in_platform(feature, policy):
        return True
    root = feature.rpartition(".")[0]
    own = module.feature.rpartition(".")[0]
    return root == own or (
        in_platform(module.feature, policy)
        and root.rpartition(".")[0] == own.rpartition(".")[0]
    )


def _private_import(module: Module, item: _Import, feature: str) -> str:
    layers = module.policy.layers
    private = layers["infrastructure"]
    shared = in_platform(feature, module.policy)
    public = [layers[key] for key in LAYERS if shared or layers[key] != private]
    path = item.resolved if item.target == feature else item.target
    folder = path.removeprefix(feature + ".").partition(".")[0]
    package = f"{feature}.{folder}"
    if folder not in public or not item.member or item.member == "*":
        return (
            f"Import a name listed in __all__ from {feature}'s "
            f"{', '.join(public[:-1])} or {public[-1]} package."
        )
    if item.resolved in module.source.paths or (
        folder != private and item.resolved.startswith(f"{feature}.{private}.")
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
