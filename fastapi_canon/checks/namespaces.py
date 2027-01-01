import ast
from collections.abc import Iterator, Mapping, Sequence
from itertools import pairwise
from typing import NamedTuple

from .inventory import Module, Problem, feature_of


class _ImportedName(NamedTuple):
    node: ast.ImportFrom
    alias: ast.alias
    target: str


def check_mapping_namespaces(modules: Sequence[Module]) -> Iterator[Problem]:
    mappings: dict[str, str] = {}
    for module in modules:
        namespace = _errors_package(module)
        if not namespace:
            continue
        for item in module.declarations:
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
    for node, alias, target in module.reuse(_imported_names):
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
            f"Use '{statement}' and errors.{short} instead of "
            f"{alias.asname or alias.name}.",
        )


def _imported_names(module: Module) -> Iterator[_ImportedName]:
    for node in module.source.syntax(module.name).facts.imports:
        if isinstance(node, ast.ImportFrom):
            resolved = module.source.imports(node, module.name)
            for alias in node.names:
                target = resolved.get(alias.asname or alias.name, "")
                yield _ImportedName(node, alias, target)


def _shared_mapping(
    module: Module, node: ast.ImportFrom, alias: ast.alias, *, namespace: str
) -> bool:
    package = namespace.removesuffix(".errors")
    feature = feature_of(package, module.policy)
    if not feature or package != f"{feature}.{module.policy.layers['presentation']}":
        return False
    if module.name == package:
        return (alias.asname or alias.name) in module.exports(package)
    return (
        module.feature != feature
        and module.imported_package(node) == package
        and alias.name in module.exports(package)
    )
