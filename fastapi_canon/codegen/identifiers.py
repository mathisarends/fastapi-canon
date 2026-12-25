import keyword
import re
from collections.abc import Iterable

from .errors import ClientNameError


def operation_path(operation_id: str) -> tuple[str, ...]:
    parts = tuple(operation_id.split("."))
    if not all(parts):
        raise ClientNameError(f"Invalid operation path: {operation_id!r}")
    return parts


def schema_name(value: str) -> str:
    name = pascal_case(value)
    if not name:
        raise ClientNameError(f"Cannot derive a type name from {value!r}")
    return "_" + name if name[0].isdigit() else name


def typescript_fields(fields: Iterable[str], *, owner: str) -> dict[str, str]:
    result: dict[str, str] = {}
    owners: dict[str, str] = {}
    for wire in fields:
        name = typescript_identifier(wire)
        if name in owners:
            raise ClientNameError(
                f"TypeScript field collision in {owner}: {owners[name]!r} and {wire!r} both map to {name!r}"
            )
        owners[name] = wire
        result[wire] = name
    return result


def typescript_identifier(value: str) -> str:
    name = _camel_case(value)
    if not name:
        raise ClientNameError(f"Cannot derive a TypeScript identifier from {value!r}")
    if name[0].isdigit() or name in {"constructor", "prototype", "then"}:
        return "_" + name
    return name


def python_identifier(value: str) -> str:
    name = snake_case(value)
    if not name:
        raise ClientNameError(f"Cannot derive a Python identifier from {value!r}")
    if name[0].isdigit():
        return "value_" + name
    return name + "_" if keyword.iskeyword(name) else name


def snake_case(value: str) -> str:
    parts = _words(value)
    return "_".join(part.lower() for part in parts)


def pascal_case(value: str) -> str:
    return "".join(part[:1].upper() + part[1:].lower() for part in _words(value))


def _camel_case(value: str) -> str:
    parts = _words(value)
    if not parts:
        return ""
    first, *rest = parts
    return first.lower() + "".join(part[:1].upper() + part[1:].lower() for part in rest)


def _words(value: str) -> tuple[str, ...]:
    separated = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", value)
    separated = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", separated)
    return tuple(part for part in re.split(r"[^A-Za-z0-9]+", separated) if part)
