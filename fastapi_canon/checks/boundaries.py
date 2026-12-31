import ast
from collections.abc import Iterator, Mapping, Sequence
from graphlib import CycleError, TopologicalSorter
from importlib.util import resolve_name
from itertools import pairwise
from typing import NamedTuple

from .inventory import Declaration, Module, Problem, feature_of, layer_of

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


def check_mapping_namespaces(
    modules: Sequence[Module], declarations: Mapping[str, Sequence[Declaration]]
) -> Iterator[Problem]:
    mappings: dict[str, str] = {}
    for module in modules:
        namespace = _errors_package(module)
        if not namespace:
            continue
        for item in declarations[module.name]:
            if item.kind != "mapping":
                continue
            mappings[f"{module.name}.{item.name}"] = namespace
            short = item.name.removesuffix("_ERROR")
            if short and short != item.name:
                yield module.problem(
                    "errors/mapping-namespace",
                    item.node.lineno,
                    f"Rename {item.name} to {short} and use errors.{short}.",
                )
    if mappings:
        for module in modules:
            yield from _mapping_imports(module, mappings)


def _errors_package(module: Module) -> str:
    parts = module.name.split(".")
    layer = module.policy.layers["presentation"]
    for depth, pair in enumerate(pairwise(parts), start=2):
        if pair == (layer, "errors"):
            return ".".join(parts[:depth])
    return ""


def _mapping_imports(module: Module, mappings: Mapping[str, str]) -> Iterator[Problem]:
    for node in module.source.syntax(module.name).facts.imports:
        if not isinstance(node, ast.ImportFrom):
            continue
        resolved = module.source.imports(node, module.name)
        for alias in node.names:
            local = alias.asname or alias.name
            target = resolved.get(local, "")
            namespace = mappings.get(target)
            if (
                not namespace
                or module.name == namespace
                or module.name.startswith(namespace + ".")
                or _shared_mapping(module, node, alias, namespace=namespace)
            ):
                continue
            parent, _, stem = (node.module or "").rpartition(".")
            if stem == "errors" and (parent or node.level):
                statement = f"from {'.' * node.level}{parent} import errors"
                name = alias.name
            else:
                owner, _, name = target.rpartition(".")
                statement = f"import {owner} as errors"
            short = name.removesuffix("_ERROR") or name
            yield module.problem(
                "errors/mapping-namespace",
                alias.lineno,
                f"Use '{statement}' and errors.{short} instead of {local}.",
            )


def _shared_mapping(
    module: Module, node: ast.ImportFrom, alias: ast.alias, *, namespace: str
) -> bool:
    package = namespace.removesuffix(".errors")
    feature = feature_of(package, module.policy)
    if not feature or package != f"{feature}.{module.policy.layers['presentation']}":
        return False
    if module.name == package:
        return (alias.asname or alias.name) in _exports(module, package)
    return (
        module.feature != feature
        and _from_package(module, node) == package
        and alias.name in _exports(module, package)
    )


def check_imports(modules: Sequence[Module]) -> Iterator[Problem]:
    graph: dict[str, dict[str, int]] = {}
    indexed = {module.name: module for module in modules}
    for module in modules:
        if not module.feature:
            continue
        edges = graph.setdefault(module.name, {})
        for node in module.source.syntax(module.name).facts.imports:
            for item in _targets(module, node):
                owner = _owner(item.resolved, indexed)
                if owner and owner != module.name:
                    edges[owner] = node.lineno
                yield from _dependency(module, item, line=node.lineno)
    yield from _cycles(graph, indexed)


def _targets(module: Module, node: ast.Import | ast.ImportFrom) -> Iterator[_Import]:
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield _Import(alias.name, alias.name)
        return
    target = _from_package(module, node)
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


def _from_package(module: Module, node: ast.ImportFrom) -> str:
    package = (
        module.name
        if module.path.name == "__init__.py"
        else module.name.rpartition(".")[0]
    )
    return resolve_name("." * node.level + (node.module or ""), package)


def _owner(name: str, modules: dict[str, Module]) -> str:
    while name and name not in modules:
        name = name.rpartition(".")[0]
    return name


def _dependency(module: Module, item: _Import, *, line: int) -> Iterator[Problem]:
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
    if item.member not in _exports(module, package):
        return (
            f"{item.member} is private. Re-export it from {package} "
            "and list it in __all__ to share it."
        )
    if item.target != package:
        return f"Import {item.member} from {package} instead of {item.target}."
    return ""


def _exports(module: Module, package: str) -> frozenset[str]:
    path = module.source.paths.get(package)
    if path is None or path.name != "__init__.py":
        return frozenset()
    return module.source.syntax(package).exports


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
