import keyword
from collections.abc import Iterable
from unicodedata import normalize

from .errors import ClientNameError

_RESERVED_TYPESCRIPT_MEMBERS = frozenset(
    {
        "constructor",
        "hasOwnProperty",
        "isPrototypeOf",
        "propertyIsEnumerable",
        "prototype",
        "then",
        "toLocaleString",
        "toString",
        "valueOf",
    }
)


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
                f"TypeScript field collision in {owner}: {owners[name]!r} and "
                f"{wire!r} both map to {name!r}"
            )
        owners[name] = wire
        result[wire] = name
    return result


def typescript_identifier(value: str) -> str:
    name = _camel_case(value)
    if not name:
        raise ClientNameError(f"Cannot derive a TypeScript identifier from {value!r}")
    if name[0].isdigit() or name in _RESERVED_TYPESCRIPT_MEMBERS:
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
    value = normalize("NFC", value)
    words: list[str] = []
    start = 0
    for index, character in enumerate(value):
        valid = (
            character.isidentifier() or character.isdecimal()
            if index == start
            else ("a" + character).isidentifier()
        )
        if character == "_" or not valid:
            if start < index:
                words.append(value[start:index])
            start = index + 1
        elif index > start and character.isupper():
            previous = value[index - 1]
            ends_acronym = previous.isupper() and value[index + 1 : index + 2].islower()
            if previous.islower() or previous.isdecimal() or ends_acronym:
                words.append(value[start:index])
                start = index
    if start < len(value):
        words.append(value[start:])
    return tuple(words)
