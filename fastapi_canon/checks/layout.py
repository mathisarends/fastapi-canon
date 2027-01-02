import ast
from collections.abc import Iterator, Sequence
from pathlib import Path

from .inventory import Declaration, Module, Problem, in_platform
from .policy import Policy
from .syntax import is_docstring

PACKAGES = {
    "service": "services",
    "repository": "repositories",
    "provider": "providers",
    "router": "routers",
    "schemas": "schemas",
    "errors": "errors",
    "mapper": "mappers",
    "gates": "gates",
    "models": "models",
    "ports": "ports",
    "background": "backgrounds",
}
_LOCATIONS = {
    "service": ("application", "service"),
    "provider": ("infrastructure", "provider"),
    "repository": ("infrastructure", "repository"),
    "model": ("infrastructure", "models"),
    "router": ("presentation", "router"),
    "background": ("presentation", "background"),
    "gate": ("presentation", "gates"),
    "schema": ("presentation", "schemas"),
    "mapping": ("presentation", "errors"),
    "exception": ("application", "errors"),
}


def check_packages(modules: Sequence[Module], policy: Policy) -> Iterator[Problem]:
    groups: dict[str, list[Module]] = {}
    for module in modules:
        if module.feature:
            groups.setdefault(module.feature, []).append(module)
    for feature, members in groups.items():
        first = members[0]
        depth = len(first.local) + int(first.path.name == "__init__.py")
        folder = first.path.parents[depth - 1] if depth else first.path
        if not folder.is_dir():
            yield first.problem("layout/feature-root", 1, f"Make {feature} a package.")
            continue
        declarations: list[Declaration] = []
        for module in members:
            declarations.extend(
                item for item in module.declarations if item.kind == "feature"
            )
        shared = in_platform(feature, policy) and not declarations
        if len(declarations) != 1 and not shared:
            yield Problem(
                "layout/feature-declaration",
                folder / "feature.py",
                1,
                f"Expected one Feature in {feature}, found {len(declarations)}.",
            )
        yield from _directories(folder, policy)


def _directories(folder: Path, policy: Policy) -> Iterator[Problem]:
    for child in sorted(folder.iterdir()):
        if (
            not child.is_dir()
            or not child.name.isidentifier()
            or child.name == "__pycache__"
            or _only_cache(child)
        ):
            continue
        if child.name not in policy.layers.values():
            yield Problem(
                "layout/feature-layers",
                child,
                1,
                f"Unknown feature layer {child.name!r}.",
            )
            continue
        if not any(p.name != "__init__.py" for p in child.rglob("*.py")):
            yield Problem(
                "layout/empty-layer", child, 1, f"Remove the empty {child.name} layer."
            )
        for stem, package in PACKAGES.items():
            path = child / f"{stem}.py"
            package_dir = child / package
            if path.is_file() and package_dir.is_dir() and not _only_cache(package_dir):
                yield Problem(
                    "layout/module-package-conflict",
                    path,
                    1,
                    f"Choose {stem}.py or {package}/, not both.",
                )


def _only_cache(folder: Path) -> bool:
    cache = folder / "__pycache__"
    return cache.is_dir() and all(entry == cache for entry in folder.iterdir())


def check_layout(module: Module) -> Iterator[Problem]:
    if module.path.stem in module.policy.generic:
        yield module.problem(
            "layout/generic-module", 1, f"Give {module.path.name} a specific name."
        )
    yield from _bindings(module)
    if not module.feature:
        return
    routers = [item for item in module.declarations if item.kind == "router"]
    if len(routers) > 1:
        yield module.problem(
            "layout/multiple-routers",
            routers[1].node.lineno,
            "Give each router its own module under routers/.",
        )
    yield from _file(module)
    for item in module.declarations:
        if item.kind == "feature":
            if module.local != ("feature",) or module.path.name != "feature.py":
                yield module.problem(
                    "layout/feature-location",
                    item.node.lineno,
                    "Move the feature declaration to feature.py.",
                )
        elif item.kind in _LOCATIONS:
            yield from _location(module, item)


def _file(module: Module) -> Iterator[Problem]:
    if module.path.name == "__init__.py":
        for node in module.body:
            if is_docstring(node) or isinstance(node, ast.Pass):
                continue
            if not module.local:
                yield module.problem(
                    "layout/package-initializer",
                    node.lineno,
                    "Keep the feature initializer empty. Export names from layers.",
                )
                return
            if not _export(node):
                yield module.problem(
                    "layout/package-initializer",
                    node.lineno,
                    "Move implementation out of __init__.py.",
                )
        return
    if len(module.local) == 1 and module.local != ("feature",):
        yield module.problem(
            "layout/feature-root", 1, f"Move {module.path.name} into a layer."
        )
    stem = module.path.stem
    feature = module.feature.rpartition(".")[2]
    parent = module.path.parent.name
    for role, plural in PACKAGES.items():
        repeated = parent == plural and stem.endswith("_" + role)
        if repeated or stem == f"{feature}_{role}":
            yield module.problem(
                "naming/module-name",
                1,
                f"Drop the repeated name in {module.path.name}.",
            )
            break


def _export(node: ast.stmt) -> bool:
    match node:
        case ast.Import() | ast.ImportFrom():
            return True
        case (
            ast.Assign(targets=[ast.Name(id="__all__")])
            | ast.AnnAssign(target=ast.Name(id="__all__"))
        ):
            return True
    return False


def _bindings(module: Module) -> Iterator[Problem]:
    for kind in ("feature", "router", "background"):
        items = [item for item in module.declarations if item.kind == kind]
        if len(items) != 1:
            continue
        item = items[0]
        expected = module.policy.name(kind)
        if item.name != expected:
            yield module.problem(
                f"naming/{kind}-name",
                item.node.lineno,
                f"Rename {item.name!r} to {expected!r} and update imports.",
            )


def _location(module: Module, item: Declaration) -> Iterator[Problem]:
    layer, stem = _LOCATIONS[item.kind]
    if item.kind == "schema" and module.layer != "presentation":
        return
    if item.kind == "exception" and module.layer == "domain":
        layer = "domain"
    if item.kind == "provider" and module.layer == "presentation":
        layer = "presentation"
    folder = module.policy.layers[layer]
    package = PACKAGES[stem]
    single = module.local == (folder, stem) and module.path.name == f"{stem}.py"
    split = len(module.local) >= 3 and module.local[:2] == (folder, package)
    if single or split:
        return
    group = "errors" if item.kind in {"exception", "mapping"} else "layout"
    yield module.problem(
        f"{group}/{item.kind}-location",
        item.node.lineno,
        f"Move {item.name} to {folder}/{stem}.py or {folder}/{package}/.",
    )
