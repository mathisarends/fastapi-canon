import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import product
from pathlib import Path

from fastapi_canon.errors import ConfigurationError

from .contracts import Review


@dataclass(frozen=True, slots=True, kw_only=True)
class ErrorCheckConfig:
    roots: tuple[Path, ...]
    references: tuple[Path, ...]
    strict: bool
    require_complete: bool
    reviewed: tuple[Review, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class CompositionCheckConfig:
    app: str
    require_complete: bool
    fail_on_warning: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class ApplicationConfig:
    name: str
    path: Path
    errors: ErrorCheckConfig | None
    composition: CompositionCheckConfig | None
    database: str | None


def load_applications(paths: Sequence[Path]) -> tuple[ApplicationConfig, ...]:
    applications = tuple(_load(path) for path in paths)
    names = [application.name for application in applications]
    for name in names:
        if names.count(name) > 1:
            raise ConfigurationError(
                f"duplicate application name {name!r}; set a distinct name in each configuration"
            )
    return applications


def _load(path: Path) -> ApplicationConfig:
    path = path.resolve()
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise ConfigurationError(f"{path}: {error}") from None
    raw = document
    if path.name == "pyproject.toml":
        raw = document.get("tool", {})
        if not isinstance(raw, dict):
            raise ConfigurationError(f"{path}: tool must be a table")
        raw = raw.get("fastapi-canon", {})
        if not isinstance(raw, dict):
            raise ConfigurationError(f"{path}: tool.fastapi-canon must be a table")
    name = raw.get("name", path.parent.name)
    if not isinstance(name, str) or not name:
        raise ConfigurationError(f"{path}: name must be a nonempty string")
    checks = raw.get("checks", {})
    _keys(checks, {"errors", "composition"}, owner="checks", path=path)
    errors = checks.get("errors")
    composition = checks.get("composition", {})
    _keys(
        composition,
        {"app", "require-complete", "fail-on"},
        owner="checks.composition",
        path=path,
    )
    codegen = raw.get("codegen", {})
    app = composition.get(
        "app", codegen.get("app") if isinstance(codegen, dict) else None
    )
    if app is not None and (not isinstance(app, str) or not app):
        raise ConfigurationError(
            f"{path}: checks.composition.app must be a nonempty string"
        )
    threshold = composition.get("fail-on", "error")
    if threshold not in ("error", "warning"):
        raise ConfigurationError(
            f"{path}: checks.composition.fail-on must be error or warning"
        )
    database = raw.get("database", {})
    _keys(database, {"target"}, owner="database", path=path)
    target = database.get("target")
    if target is not None and (not isinstance(target, str) or not target):
        raise ConfigurationError(f"{path}: database.target must be a nonempty string")
    return ApplicationConfig(
        name=name,
        path=path,
        database=target,
        errors=None if errors is None else _errors(errors, path),
        composition=None
        if app is None
        else CompositionCheckConfig(
            app=app,
            require_complete=_flag(composition, "require-complete", path),
            fail_on_warning=threshold == "warning",
        ),
    )


def _errors(value: object, path: Path) -> ErrorCheckConfig:
    _keys(
        value,
        {"roots", "reference-roots", "strict", "require-complete", "reviewed"},
        owner="checks.errors",
        path=path,
    )
    assert isinstance(value, dict)
    roots = _directories(value.get("roots"), "roots", path)
    if not roots:
        raise ConfigurationError(
            f"{path}: checks.errors.roots must name at least one root"
        )
    return ErrorCheckConfig(
        roots=roots,
        references=_directories(
            value.get("reference-roots", []), "reference-roots", path
        ),
        strict=_flag(value, "strict", path),
        require_complete=_flag(value, "require-complete", path),
        reviewed=_reviewed(value.get("reviewed", []), path),
    )


def _reviewed(value: object, path: Path) -> tuple[Review, ...]:
    if not isinstance(value, list):
        raise ConfigurationError(
            f"{path}: checks.errors.reviewed must be an array of tables"
        )
    reviews: list[Review] = []
    for entry in value:
        _keys(
            entry,
            {"operations", "errors", "through", "reason"},
            owner="checks.errors.reviewed",
            path=path,
        )
        operations = _names(entry.get("operations"), "reviewed.operations", path)
        errors = _names(entry.get("errors"), "reviewed.errors", path)
        through = _text(entry.get("through"), "through", path)
        reason = _text(entry.get("reason"), "reason", path)
        if not operations or not errors:
            raise ConfigurationError(
                f"{path}: checks.errors.reviewed needs operations and errors"
            )
        reviews.extend(
            Review(operation, error, through, reason)
            for operation, error in product(operations, errors)
        )
    return tuple(reviews)


def _directories(value: object, key: str, path: Path) -> tuple[Path, ...]:
    names = _names(value, key, path)
    directories = tuple((path.parent / item).resolve() for item in names)
    for directory in directories:
        if not directory.is_dir():
            raise ConfigurationError(
                f"{path}: checks.errors.{key} is not a directory: {directory}"
            )
    return directories


def _text(value: object, key: str, path: Path) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(
            f"{path}: checks.errors.reviewed.{key} must be a nonempty string"
        )
    return value


def _names(value: object, key: str, path: Path) -> list[str]:
    names = (
        [item for item in value if isinstance(item, str) and item]
        if isinstance(value, list)
        else []
    )
    if (
        not isinstance(value, list)
        or len(names) != len(value)
        or len(set(names)) != len(names)
    ):
        raise ConfigurationError(
            f"{path}: checks.errors.{key} must be unique nonempty strings"
        )
    return names


def _flag(table: dict[str, object], key: str, path: Path) -> bool:
    value = table.get(key, False)
    if type(value) is not bool:
        raise ConfigurationError(f"{path}: {key} must be a boolean")
    return value


def _keys(value: object, allowed: set[str], *, owner: str, path: Path) -> None:
    if not isinstance(value, dict):
        raise ConfigurationError(f"{path}: {owner} must be a table")
    unknown = value.keys() - allowed
    if unknown:
        raise ConfigurationError(
            f"{path}: unknown settings in {owner}: {', '.join(sorted(unknown))}"
        )
