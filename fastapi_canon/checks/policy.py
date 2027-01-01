from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from keyword import iskeyword
from pathlib import Path
from types import MappingProxyType
from typing import Self

from fastapi_canon.errors import ConfigurationError

from .options import (
    THRESHOLDS,
    Threshold,
    check_keys,
    require_complete,
    string_list,
    threshold,
)
from .rules import GROUPS, RULES

LAYERS = ("domain", "application", "infrastructure", "presentation")
_FIELDS = {
    "roots",
    "reference-roots",
    "features",
    "platform",
    "select",
    "ignore",
    "per-file-ignores",
    "rules",
    "layout",
    "fail-on",
    "require-complete",
}
_PARAMETERS = {
    "naming/router-name": "name",
    "naming/feature-name": "name",
    "naming/background-name": "name",
    "layout/generic-module": "names",
}


@dataclass(frozen=True, slots=True)
class FileIgnore:
    rules: frozenset[str]
    paths: tuple[str, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class Policy:
    roots: tuple[Path, ...]
    references: tuple[Path, ...] = ()
    features: tuple[str, ...] = ()
    platform: tuple[str, ...] = ()
    select: frozenset[str] = frozenset()
    ignore: frozenset[str] = frozenset()
    levels: Mapping[str, Threshold] = field(default_factory=dict)
    names: Mapping[str, str] = field(default_factory=dict)
    generic: tuple[str, ...] = ("utils", "helpers", "common")
    layers: Mapping[str, str] = field(default_factory=lambda: {k: k for k in LAYERS})
    per_file_ignores: tuple[FileIgnore, ...] = ()
    fail_on: Threshold = Threshold.ERROR
    require_complete: bool = False

    def name(self, kind: str) -> str:
        return self.names.get(f"naming/{kind}-name", kind)

    def located(self, modules: Collection[str]) -> Self:
        for root in (*self.features, *self.platform):
            if not any(name.startswith(root + ".") for name in modules):
                raise ConfigurationError(
                    f"no feature modules under {root!r} in the source roots"
                )
        if self.platform:
            return self
        parents = {root.rpartition(".")[0] for root in self._feature_roots(modules)}
        candidates = sorted(f"{parent}.platform" for parent in parents if parent)
        found = tuple(
            root
            for root in candidates
            if any(name.startswith(root + ".") for name in modules)
        )
        return replace(self, platform=found)

    def _feature_roots(self, modules: Collection[str]) -> Collection[str]:
        if self.features:
            return self.features
        roots: set[str] = set()
        for name in modules:
            parts = name.split(".")
            if "features" in parts[:-1]:
                roots.add(".".join(parts[: parts.index("features") + 1]))
        return roots

    def enabled(
        self, selected: Sequence[str] = (), *, ignored: Sequence[str] = ()
    ) -> dict[str, Threshold]:
        chosen = _expand(selected) if selected else self.select
        active = chosen - self.ignore - _expand(ignored)
        return {
            code: self.levels.get(code, self.levels.get(rule.group, rule.severity))
            for code, rule in RULES.items()
            if code in active
        }


def read_policy(value: object, path: Path) -> Policy:
    try:
        return _policy(value, path)
    except ConfigurationError as error:
        raise ConfigurationError(f"{path}: checks.structure: {error}") from None


def _policy(value: object, path: Path) -> Policy:
    check_keys(value, _FIELDS, owner="checks.structure", path=path)
    assert isinstance(value, dict)
    default_root = "src" if (path.parent / "src").is_dir() else "."
    roots = _items(value.get("roots", [default_root]), "roots", path)
    references = string_list(
        value.get("reference-roots", []), "structure.reference-roots", path
    )
    features = _packages(value.get("features", []), "features", path)
    platform = _packages(value.get("platform", []), "platform", path)
    for name in platform:
        if any(_overlap(name, other) for other in features):
            raise ConfigurationError(f"overlapping feature packages: {name}")
    rules = value.get("rules", {})
    if not isinstance(rules, dict):
        raise ConfigurationError("rules must be a table")
    levels: dict[str, Threshold] = {}
    names: dict[str, str] = {}
    generic: tuple[str, ...] = ("utils", "helpers", "common")
    for code, setting in rules.items():
        _validate_selector(code)
        if isinstance(setting, dict):
            _check_options(code, setting, path)
            if "name" in setting:
                names[code] = _identifier(setting["name"])
            if "names" in setting:
                items = _items(setting["names"], code, path)
                generic = tuple(map(_identifier, items))
            setting = setting.get("severity")
        if setting not in THRESHOLDS:
            raise ConfigurationError(f"{code}: expected error, warning or note")
        levels[code] = Threshold(setting)
    return Policy(
        roots=tuple((path.parent / root).resolve() for root in roots),
        references=tuple((path.parent / root).resolve() for root in references),
        features=features,
        platform=platform,
        select=_expand(string_list(value.get("select", []), "structure.select", path)),
        ignore=_expand(string_list(value.get("ignore", []), "structure.ignore", path)),
        levels=MappingProxyType(levels),
        names=MappingProxyType(names),
        generic=generic,
        layers=_layers(value.get("layout", {}), path),
        per_file_ignores=_file_ignores(value.get("per-file-ignores", []), path),
        fail_on=threshold(value, "structure", path, allowed=THRESHOLDS),
        require_complete=require_complete(value, path),
    )


def _overlap(first: str, second: str) -> bool:
    return f"{first}.".startswith(f"{second}.") or f"{second}.".startswith(f"{first}.")


def _packages(value: object, key: str, path: Path) -> tuple[str, ...]:
    packages = string_list(value, f"structure.{key}", path)
    for name in packages:
        for part in name.split("."):
            _identifier(part)
        if any(name.startswith(f"{other}.") for other in packages):
            raise ConfigurationError(f"overlapping feature packages: {name}")
    return tuple(packages)


def _identifier(value: object) -> str:
    if not isinstance(value, str) or not value.isidentifier() or iskeyword(value):
        raise ConfigurationError(f"expected a Python identifier, got {value!r}")
    return value


def _layers(value: object, path: Path) -> Mapping[str, str]:
    check_keys(value, set(LAYERS), owner="layout", path=path)
    assert isinstance(value, dict)
    layers = {key: _identifier(value.get(key, key)) for key in LAYERS}
    if len(set(layers.values())) != len(layers) or "feature" in layers.values():
        raise ConfigurationError("layer names must be distinct and cannot be feature")
    return MappingProxyType(layers)


def _file_ignores(value: object, path: Path) -> tuple[FileIgnore, ...]:
    if not isinstance(value, list):
        raise ConfigurationError("per-file-ignores must be an array of tables")
    result: list[FileIgnore] = []
    for entry in value:
        check_keys(
            entry, {"rules", "paths", "reason"}, owner="per-file-ignores", path=path
        )
        assert isinstance(entry, dict)
        rules = _expand(_items(entry.get("rules"), "per-file-ignores.rules", path))
        paths = _items(entry.get("paths"), "per-file-ignores.paths", path)
        reason = entry.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ConfigurationError("per-file-ignores needs a nonempty reason")
        result.append(FileIgnore(rules, paths, reason))
    return tuple(result)


def _items(value: object, key: str, path: Path) -> tuple[str, ...]:
    items = string_list(value, f"structure.{key}", path)
    if not items or not all(item.strip() for item in items):
        raise ConfigurationError(f"{key} needs at least one nonempty string")
    return tuple(items)


def _expand(selectors: Sequence[str]) -> frozenset[str]:
    codes: set[str] = set()
    for selector in selectors:
        if selector == "ALL":
            codes.update(RULES)
        elif selector in RULES:
            codes.add(selector)
        else:
            _validate_selector(selector)
            codes.update(code for code, rule in RULES.items() if rule.group == selector)
    return frozenset(codes)


def _validate_selector(code: str) -> None:
    if code not in GROUPS and code not in RULES:
        raise ConfigurationError(
            f"unknown rule or group {code!r}. Run fastapi-canon rules."
        )


def _check_options(code: str, setting: object, path: Path) -> None:
    parameter = _PARAMETERS.get(code)
    allowed = {"severity"}
    if parameter:
        allowed.add(parameter)
    check_keys(setting, allowed, owner=code, path=path)
