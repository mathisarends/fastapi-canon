from enum import StrEnum
from pathlib import Path

from fastapi_canon.errors import ConfigurationError


class Threshold(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    NOTE = "note"


THRESHOLDS = tuple(Threshold)


def string_list(value: object, key: str, path: Path) -> list[str]:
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


def require_complete(table: dict[str, object], path: Path) -> bool:
    return boolean(table, "require-complete", path)


def boolean(table: dict[str, object], key: str, path: Path) -> bool:
    value = table.get(key, False)
    if type(value) is not bool:
        raise ConfigurationError(f"{path}: {key} must be a boolean")
    return value


def threshold(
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


def check_keys(value: object, allowed: set[str], *, owner: str, path: Path) -> None:
    if not isinstance(value, dict):
        raise ConfigurationError(f"{path}: {owner} must be a table")
    unknown = value.keys() - allowed
    if unknown:
        raise ConfigurationError(
            f"{path}: unknown settings in {owner}: {', '.join(sorted(unknown))}"
        )
