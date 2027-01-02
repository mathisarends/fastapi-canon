import json
import re
from collections.abc import Mapping, Sequence, Set
from decimal import Decimal
from enum import EnumType
from pathlib import PurePath
from types import NoneType, UnionType
from typing import Annotated, Literal, TypeAliasType, Union, get_args, get_origin

from pydantic import AnyUrl, BaseModel, Json, MongoDsn, NatsDsn, PostgresDsn
from pydantic.fields import FieldInfo

from fastapi_canon.composition.environment import EnvironmentField
from fastapi_canon.errors import ConfigurationError

from .settings_values import HiddenDefault, is_secret, plain_value, value_text

_KINDS: tuple[tuple[type | tuple[type, ...], str], ...] = (
    (bool, "boolean"),
    (int, "integer"),
    ((float, Decimal), "number"),
    ((str, bytes), "string"),
    (PurePath, "path"),
    ((AnyUrl, MongoDsn, NatsDsn, PostgresDsn), "url"),
    ((BaseModel, Mapping, Sequence, Set), "json"),
)


def dotenv_entry(variable: EnvironmentField) -> str:
    name, field = variable.name, variable.field
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name):
        raise ConfigurationError(f"Invalid dotenv variable name {name!r}")
    secret = is_secret(field.annotation)
    reads_json = _reads_json(variable)
    kind = "secret" if secret else _kind(field.annotation, reads_json=reads_json)
    required = "Required" if field.is_required() else "Optional"
    default, note = "", ""
    if field.repr and not secret:
        try:
            default = _default(field, reads_json=reads_json)
        except HiddenDefault as hidden:
            note = str(hidden)
    description = " ".join((field.description or "").splitlines())
    lines = (description, f"{required} | {kind}", note)
    comments = "".join(f"# {line}\n" for line in lines if line)
    marker = "" if field.is_required() else "# "
    return f"{comments}{marker}{name}={default}\n"


def _reads_json(variable: EnvironmentField) -> bool:
    from pydantic_settings import ForceDecode, NoDecode  # noqa: PLC0415 -- only Settings classes are exported

    metadata = _metadata(variable.field)
    if _is_json(variable.field.annotation, metadata):
        return True
    if NoDecode in metadata:
        return False
    return variable.decoding_enabled or ForceDecode in metadata


def _metadata(field: FieldInfo) -> tuple[object, ...]:
    annotation: object = field.annotation
    while isinstance(alias := get_origin(annotation) or annotation, TypeAliasType):
        annotation = alias.__value__
    if get_origin(annotation) is Annotated:
        return (*field.metadata, *get_args(annotation)[1:])
    return tuple(field.metadata)


def _kind(annotation: object, *, reads_json: bool) -> str:
    if isinstance(annotation, TypeAliasType):
        return _kind(annotation.__value__, reads_json=reads_json)
    origin, arguments = get_origin(annotation), get_args(annotation)
    if origin is Literal:
        return _choices(arguments)
    if origin is Annotated:
        return _kind(arguments[0], reads_json=reads_json)
    if origin in (Union, UnionType):
        members = (
            _kind(arg, reads_json=reads_json)
            for arg in arguments
            if arg is not NoneType
        )
        return ", ".join(dict.fromkeys(members))
    model = origin or annotation
    if isinstance(model, EnumType):
        return _choices(tuple(model))
    kind = _type_kind(model) if isinstance(model, type) else "value"
    return "value" if kind == "json" and not reads_json else kind


def _is_json(annotation: object, metadata: Sequence[object] = ()) -> bool:
    if annotation is Json or any(type(item) is Json for item in metadata):
        return True
    if isinstance(annotation, TypeAliasType):
        return _is_json(annotation.__value__)
    origin, arguments = get_origin(annotation), get_args(annotation)
    if origin is Annotated:
        return _is_json(arguments[0], arguments[1:])
    return origin in (Union, UnionType) and any(map(_is_json, arguments))


def _type_kind(model: type) -> str:
    return next((kind for base, kind in _KINDS if issubclass(model, base)), "value")


def _choices(values: Sequence[object]) -> str:
    try:
        return ", ".join(map(_choice, values))
    except HiddenDefault:
        return "value"


def _choice(value: object) -> str:
    text = value_text(plain_value(value))
    return text if re.fullmatch(r"[^\s,'\"]+", text) else _quoted(text)


def _default(field: FieldInfo, *, reads_json: bool) -> str:
    if field.is_required() or field.default_factory or field.default is None:
        return ""
    value = plain_value(field.default)
    if isinstance(value, (list, dict)) and not reads_json:
        raise HiddenDefault("Default hidden: the variable is not read as JSON")
    text = value_text(value)
    if "${" in text:
        literal = json.dumps(text, ensure_ascii=False)
        raise HiddenDefault(f"Default, which dotenv would expand: {literal}")
    return text if isinstance(value, (int, float)) else _quoted(text)


def _quoted(text: str) -> str:
    escaped = text.replace("\\", "\\\\")
    if "\n" in text or "\r" in text:
        for character, escape in (('"', '\\"'), ("\n", "\\n"), ("\r", "\\r")):
            escaped = escaped.replace(character, escape)
        return f'"{escaped}"'
    return "'" + escaped.replace("'", "\\'") + "'"
