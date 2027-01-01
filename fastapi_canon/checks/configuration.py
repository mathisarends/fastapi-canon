from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi_canon.configuration import (
    DatabaseTargetKind,
    configured_app,
    configured_workers,
    read_configuration,
    target_list,
)
from fastapi_canon.errors import ConfigurationError

from .options import (
    THRESHOLDS,
    Threshold,
    boolean,
    check_keys,
    require_complete,
    string_list,
    threshold,
)
from .policy import Policy, read_policy

if TYPE_CHECKING:
    from .contracts import Review

_PUBLIC = ("public-operations", "public-mcp-operations")


@dataclass(frozen=True, slots=True, kw_only=True)
class ErrorCheckConfig:
    roots: tuple[Path, ...]
    references: tuple[Path, ...]
    external: tuple[str, ...]
    fail_on: Threshold
    require_complete: bool
    reviewed: tuple[Review, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class GatePolicy:
    public_operations: tuple[str, ...]
    public_mcp_operations: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class CompositionCheckConfig:
    app: str | None
    workers: tuple[str, ...]
    require_complete: bool
    require_installed: tuple[str, ...]
    gates: GatePolicy | None
    fail_on_warning: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class SettingsExportConfig:
    targets: tuple[str, ...]
    output: Path | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ApplicationConfig:
    name: str
    path: Path
    structure: Policy | None = None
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
    check_keys(database, {"app", "database"}, owner="database", path=path)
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


def load_settings_export(path: Path) -> SettingsExportConfig:
    raw = read_configuration(path)
    settings = raw.settings
    check_keys(settings, {"targets", "output"}, owner="settings", path=path)
    assert isinstance(settings, dict)
    app = configured_app(raw)
    workers = configured_workers(raw, path=path)
    targets = target_list(
        settings.get("targets", [*([] if app is None else [app]), *workers]),
        path=path,
        rule="app and settings.targets must name module:attribute targets",
    )
    if not targets:
        raise ConfigurationError(
            f"{path}: set app, workers or [settings] targets, or pass a target"
        )
    output = settings.get("output")
    if output is None:
        return SettingsExportConfig(targets=targets, output=None)
    if not isinstance(output, str) or not output.strip():
        raise ConfigurationError(f"{path}: settings.output must be a nonempty string")
    if Path(output).name == ".env":
        raise ConfigurationError(
            f"{path}: settings.output must not be .env, because each export would "
            "replace your values. Use .env.example"
        )
    return SettingsExportConfig(targets=targets, output=path.parent / output)


def _load(path: Path, override: str | None) -> ApplicationConfig:
    path = path.resolve()
    raw = read_configuration(path)
    name = raw.name
    if not isinstance(name, str) or not name:
        raise ConfigurationError(f"{path}: name must be a nonempty string")
    checks = raw.checks
    check_keys(
        checks, {"errors", "composition", "structure"}, owner="checks", path=path
    )
    assert isinstance(checks, dict)
    structure = (
        read_policy(checks["structure"], path) if "structure" in checks else None
    )
    errors = checks.get("errors")
    composition = checks.get("composition", {})
    check_keys(
        composition,
        {
            "app",
            "require-complete",
            "require-installed",
            "fail-on",
            "require-gates",
            *_PUBLIC,
        },
        owner="checks.composition",
        path=path,
    )
    configured = composition.get("app", configured_app(raw))
    app = configured if override is None else override
    if app is not None and (not isinstance(app, str) or not app):
        raise ConfigurationError(
            f"{path}: checks.composition.app must be a nonempty string"
        )
    fail_on = threshold(composition, "composition", path, allowed=THRESHOLDS[:2])
    required = string_list(
        composition.get("require-installed", []),
        "composition.require-installed",
        path,
    )
    gates = _gates(composition, path)
    error_check = None if errors is None else _errors(errors, path)
    workers = configured_workers(raw, path=path) if override is None else ()
    every_target = override is None or (app == configured and not raw.workers)
    composition_check = (
        None
        if app is None and not workers
        else CompositionCheckConfig(
            app=app,
            workers=workers,
            require_complete=require_complete(composition, path),
            require_installed=tuple(required) if app == configured else (),
            gates=gates if every_target else None,
            fail_on_warning=fail_on == "warning",
        )
    )
    return ApplicationConfig(
        name=name,
        path=path,
        structure=structure,
        errors=error_check,
        composition=composition_check,
    )


def _gates(table: dict[str, object], path: Path) -> GatePolicy | None:
    required = boolean(table, "require-gates", path)
    operations, mcp_operations = (
        tuple(string_list(table.get(key, []), f"composition.{key}", path))
        for key in _PUBLIC
    )
    if required:
        return GatePolicy(
            public_operations=operations, public_mcp_operations=mcp_operations
        )
    for key in _PUBLIC:
        if key in table:
            raise ConfigurationError(
                f"{path}: checks.composition.{key} needs require-gates = true"
            )
    return None


def _errors(value: object, path: Path) -> ErrorCheckConfig:
    check_keys(
        value,
        {
            "roots",
            "reference-roots",
            "external",
            "fail-on",
            "require-complete",
            "reviewed",
        },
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
        external=_packages(value.get("external", []), path),
        fail_on=threshold(value, "errors", path, allowed=THRESHOLDS),
        require_complete=require_complete(value, path),
        reviewed=_reviewed(value.get("reviewed", []), path),
    )


def _packages(value: object, path: Path) -> tuple[str, ...]:
    names = string_list(value, "errors.external", path)
    for name in names:
        if not name.isidentifier():
            raise ConfigurationError(
                f"{path}: checks.errors.external must name top-level packages: {name}"
            )
    return tuple(names)


def _reviewed(value: object, path: Path) -> tuple[Review, ...]:
    if not isinstance(value, list):
        raise ConfigurationError(
            f"{path}: checks.errors.reviewed must be an array of tables"
        )
    if not value:
        return ()
    from .contracts import Review  # noqa: PLC0415 -- only error reviews need the contract analyzer

    reviews: list[Review] = []
    for entry in value:
        check_keys(
            entry,
            {"operations", "errors", "through", "reason"},
            owner="checks.errors.reviewed",
            path=path,
        )
        operations: list[str] | list[None] = (
            string_list(entry["operations"], "errors.reviewed.operations", path)
            if "operations" in entry
            else [None]
        )
        errors = string_list(entry.get("errors"), "errors.reviewed.errors", path)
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
    names = string_list(value, f"errors.{key}", path)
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
