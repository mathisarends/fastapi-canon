from collections.abc import Sequence
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from typing import Literal, get_args

from fastapi_canon.configuration import (
    DatabaseTargetKind,
    configured_app,
    configured_workers,
    read_configuration,
)
from fastapi_canon.errors import ConfigurationError

from .contracts import Review

type Threshold = Literal["error", "warning", "note"]
THRESHOLDS: tuple[Threshold, ...] = get_args(Threshold.__value__)


@dataclass(frozen=True, slots=True, kw_only=True)
class ErrorCheckConfig:
    roots: tuple[Path, ...]
    references: tuple[Path, ...]
    fail_on: Threshold
    require_complete: bool
    reviewed: tuple[Review, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class CompositionCheckConfig:
    app: str | None
    workers: tuple[str, ...]
    require_complete: bool
    require_installed: tuple[str, ...]
    fail_on_warning: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class ApplicationConfig:
    name: str
    path: Path
    errors: ErrorCheckConfig | None
    composition: CompositionCheckConfig | None


def load_applications(
    paths: Sequence[Path], *, app: str | None = None
) -> tuple[ApplicationConfig, ...]:
    if app is not None and len(paths) != 1:
        raise ConfigurationError("--app needs a single --config")
    applications = tuple(_load(path, app) for path in paths)
    names = [application.name for application in applications]
    for name in names:
        if names.count(name) > 1:
            raise ConfigurationError(
                f"duplicate application name {name!r}; set a distinct name in "
                "each configuration"
            )
    return applications


def load_database_target(path: Path) -> tuple[DatabaseTargetKind, str]:
    path = path.resolve()
    raw = read_configuration(path)
    database = raw.database
    _keys(database, {"app", "database"}, owner="database", path=path)
    assert isinstance(database, dict)
    if "app" in database and "database" in database:
        raise ConfigurationError(
            f"{path}: select only one of [database] app or database"
        )
    kind: DatabaseTargetKind = "database" if "database" in database else "app"
    target = database.get(kind, raw.app)
    if not isinstance(target, str) or not target.strip():
        raise ConfigurationError(
            f"{path}: set [database] app or database, or pass --app or --database"
        )
    return kind, target


def _load(path: Path, override: str | None) -> ApplicationConfig:
    path = path.resolve()
    raw = read_configuration(path)
    name = raw.name
    if not isinstance(name, str) or not name:
        raise ConfigurationError(f"{path}: name must be a nonempty string")
    checks = raw.checks
    _keys(checks, {"errors", "composition"}, owner="checks", path=path)
    assert isinstance(checks, dict)
    errors = checks.get("errors")
    composition = checks.get("composition", {})
    _keys(
        composition,
        {"app", "require-complete", "require-installed", "fail-on"},
        owner="checks.composition",
        path=path,
    )
    configured = composition.get("app", configured_app(raw))
    app = configured if override is None else override
    if app is not None and (not isinstance(app, str) or not app):
        raise ConfigurationError(
            f"{path}: checks.composition.app must be a nonempty string"
        )
    fail_on = _threshold(composition, "composition", path, allowed=THRESHOLDS[:2])
    required = _names(
        composition.get("require-installed", []),
        "composition.require-installed",
        path,
    )
    error_check = None if errors is None else _errors(errors, path)
    workers = configured_workers(raw, path=path) if override is None else ()
    composition_check = (
        None
        if app is None and not workers
        else CompositionCheckConfig(
            app=app,
            workers=workers,
            require_complete=_flag(composition, "require-complete", path),
            require_installed=tuple(required) if app == configured else (),
            fail_on_warning=fail_on == "warning",
        )
    )
    return ApplicationConfig(
        name=name, path=path, errors=error_check, composition=composition_check
    )


def _errors(value: object, path: Path) -> ErrorCheckConfig:
    _keys(
        value,
        {"roots", "reference-roots", "fail-on", "require-complete", "reviewed"},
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
        fail_on=_threshold(value, "errors", path, allowed=THRESHOLDS),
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
        operations: list[str] | list[None] = (
            _names(entry["operations"], "errors.reviewed.operations", path)
            if "operations" in entry
            else [None]
        )
        errors = _names(entry.get("errors"), "errors.reviewed.errors", path)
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
    names = _names(value, f"errors.{key}", path)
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
            f"{path}: checks.{key} must be unique nonempty strings"
        )
    return names


def _threshold(
    table: dict[str, object],
    check: str,
    path: Path,
    *,
    allowed: tuple[Threshold, ...],
) -> Threshold:
    value = table.get("fail-on", "error")
    for threshold in allowed:
        if value == threshold:
            return threshold
    names = f"{', '.join(allowed[:-1])} or {allowed[-1]}"
    raise ConfigurationError(f"{path}: checks.{check}.fail-on must be {names}")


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
