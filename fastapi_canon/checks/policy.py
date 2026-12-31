from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from keyword import iskeyword
from pathlib import Path
from types import MappingProxyType

from fastapi_canon.errors import ConfigurationError

from .options import THRESHOLDS, Threshold, check_keys, string_list, threshold
from .rules import GROUPS, RULES

LAYERS = ("domain", "application", "infrastructure", "presentation")
_FIELDS = {"roots", "features", "preset", "rules", "layout", "ignore", "fail-on"}
_PARAMETERS = {
    "naming/router-name": "name",
    "naming/feature-name": "name",
    "naming/background-name": "name",
    "layout/generic-module": "names",
}


@dataclass(frozen=True, slots=True)
class Ignore:
    rules: tuple[str, ...]
    paths: tuple[str, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class Policy:
    roots: tuple[Path, ...]
    features: tuple[str, ...] = ()
    canonical: bool = field(default=False, kw_only=True)
    levels: Mapping[str, str] = field(default_factory=dict)
    names: Mapping[str, str] = field(default_factory=dict)
    generic: tuple[str, ...] = ("utils", "helpers", "common")
    layers: Mapping[str, str] = field(default_factory=lambda: {k: k for k in LAYERS})
    ignore: tuple[Ignore, ...] = ()
    fail_on: Threshold = Threshold.ERROR

    def name(self, kind: str) -> str:
        return self.names.get(f"naming/{kind}-name", kind)

    def enabled(self, selected: Sequence[str], *, preset: bool) -> dict[str, Threshold]:
        for selector in selected:
            _validate_selector(selector)
        result: dict[str, Threshold] = {}
        for code, rule in RULES.items():
            default = rule.severity if self.canonical or preset else "off"
            group = self.levels.get(rule.group, default)
            level = self.levels.get(code, group)
            if selected:
                if code not in selected and rule.group not in selected:
                    continue
                if level == "off":
                    level = "error"
            if level != "off":
                result[code] = Threshold(level)
        return result


def read_policy(value: object, path: Path) -> Policy:
    try:
        return _policy(value, path)
    except ConfigurationError as error:
        raise ConfigurationError(f"{path}: checks.structure: {error}") from None


def identifier(value: object) -> str:
    if not isinstance(value, str) or not value.isidentifier() or iskeyword(value):
        raise ConfigurationError(f"expected a Python identifier, got {value!r}")
    return value


def _policy(value: object, path: Path) -> Policy:
    check_keys(value, _FIELDS, owner="checks.structure", path=path)
    assert isinstance(value, dict)
    roots = _items(value.get("roots"), "roots", path)
    features = _packages(value.get("features", []), path)
    if value.get("preset", "canonical") != "canonical":
        raise ConfigurationError("unknown preset, expected 'canonical'")
    rules = value.get("rules", {})
    if not isinstance(rules, dict):
        raise ConfigurationError("rules must be a table")
    levels: dict[str, str] = {}
    names: dict[str, str] = {}
    generic: tuple[str, ...] = ("utils", "helpers", "common")
    for code, setting in rules.items():
        _validate_selector(code)
        if isinstance(setting, dict):
            _check_options(code, setting, path)
            if "name" in setting:
                names[code] = identifier(setting["name"])
            if "names" in setting:
                items = _items(setting["names"], code, path)
                generic = tuple(map(identifier, items))
            setting = setting.get("severity")
        if setting not in (*THRESHOLDS, "off"):
            raise ConfigurationError(f"{code}: expected error, warning, note or off")
        levels[code] = setting
    return Policy(
        roots=tuple((path.parent / root).resolve() for root in roots),
        features=features,
        canonical="preset" in value,
        levels=MappingProxyType(levels),
        names=MappingProxyType(names),
        generic=generic,
        layers=_layers(value.get("layout", {}), path),
        ignore=_ignores(value.get("ignore", []), path),
        fail_on=threshold(value, "structure", path, allowed=THRESHOLDS),
    )


def _packages(value: object, path: Path) -> tuple[str, ...]:
    packages = string_list(value, "structure.features", path)
    for name in packages:
        for part in name.split("."):
            identifier(part)
        if any(name.startswith(f"{other}.") for other in packages):
            raise ConfigurationError(f"overlapping feature packages: {name}")
    return tuple(packages)


def _layers(value: object, path: Path) -> Mapping[str, str]:
    check_keys(value, set(LAYERS), owner="layout", path=path)
    assert isinstance(value, dict)
    layers = {key: identifier(value.get(key, key)) for key in LAYERS}
    if len(set(layers.values())) != len(layers) or "feature" in layers.values():
        raise ConfigurationError("layer names must be distinct and cannot be feature")
    return MappingProxyType(layers)


def _ignores(value: object, path: Path) -> tuple[Ignore, ...]:
    if not isinstance(value, list):
        raise ConfigurationError("ignore must be an array of tables")
    result: list[Ignore] = []
    for entry in value:
        check_keys(entry, {"rules", "paths", "reason"}, owner="ignore", path=path)
        assert isinstance(entry, dict)
        rules = _items(entry.get("rules"), "ignore.rules", path)
        for rule in rules:
            _validate_selector(rule)
        paths = _items(entry.get("paths"), "ignore.paths", path)
        reason = entry.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ConfigurationError("ignore needs a nonempty reason")
        result.append(Ignore(rules, paths, reason))
    return tuple(result)


def _items(value: object, key: str, path: Path) -> tuple[str, ...]:
    items = string_list(value, f"structure.{key}", path)
    if not items or not all(item.strip() for item in items):
        raise ConfigurationError(f"{key} needs at least one nonempty string")
    return tuple(items)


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
