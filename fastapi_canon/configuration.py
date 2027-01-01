import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .errors import ConfigurationError

type DatabaseTargetKind = Literal["app", "database"]


@dataclass(frozen=True, slots=True, kw_only=True)
class ProjectConfig:
    name: object
    app: object
    workers: object
    codegen: object
    checks: object
    database: object
    settings: object


def config_path() -> Path:
    local = Path("fastapi-canon.toml")
    project = Path("pyproject.toml")
    if not local.exists():
        return project
    if _has_canon_table(project):
        print(
            "fastapi-canon: using fastapi-canon.toml and ignoring "
            "[tool.fastapi-canon] in pyproject.toml; keep the settings in one file",
            file=sys.stderr,
        )
    return local


def read_configuration(path: Path) -> ProjectConfig:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise ConfigurationError(f"{path}: {error}") from None
    if path.name == "pyproject.toml":
        tool = raw.get("tool", {})
        if not isinstance(tool, dict):
            raise ConfigurationError(f"{path}: tool must be a table")
        raw = tool.get("fastapi-canon", {})
        if not isinstance(raw, dict):
            raise ConfigurationError(f"{path}: tool.fastapi-canon must be a table")
    return ProjectConfig(
        name=raw.get("name", path.parent.name),
        app=raw.get("app"),
        workers=raw.get("workers", []),
        codegen=raw.get("codegen", {}),
        checks=raw.get("checks", {}),
        database=raw.get("database", {}),
        settings=raw.get("settings", {}),
    )


def configured_app(config: ProjectConfig) -> object:
    if config.app is not None:
        return config.app
    return config.codegen.get("app") if isinstance(config.codegen, dict) else None


def _has_canon_table(project: Path) -> bool:
    try:
        tool = tomllib.loads(project.read_text(encoding="utf-8")).get("tool")
    except (OSError, ValueError):
        return False
    return isinstance(tool, dict) and "fastapi-canon" in tool


def configured_workers(config: ProjectConfig, *, path: Path) -> tuple[str, ...]:
    return target_list(
        config.workers, path=path, rule="workers must be an array of module:worker"
    )


def target_list(value: object, *, path: Path, rule: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ConfigurationError(f"{path}: {rule}")
    return tuple(value)
