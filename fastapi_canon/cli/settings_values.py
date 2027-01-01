import json
import re
from collections.abc import Mapping, Sequence, Set
from dataclasses import fields, is_dataclass
from enum import Enum
from pathlib import PurePath
from typing import TypeAliasType, get_args, get_origin

from pydantic import BaseModel, JsonValue, RootModel, Secret, SecretBytes, SecretStr
from pydantic_core import to_jsonable_python

from fastapi_canon.composition.environment import environment_fields

_SECRETS = (SecretStr, SecretBytes, Secret)
_URL_PASSWORD = re.compile(r"://[^/?#:]*:(?!\d+(?:[/?#]|$))[^@]+@")


class HiddenDefault(Exception):
    pass


def is_secret(annotation: object) -> bool:
    if isinstance(annotation, TypeAliasType):
        return is_secret(annotation.__value__)
    model = get_origin(annotation) or annotation
    if isinstance(model, type) and issubclass(model, _SECRETS):
        return True
    return any(map(is_secret, get_args(annotation)))


def value_text(value: JsonValue) -> str:
    match value:
        case str():
            return value
        case float():
            return str(value)
        case _:
            return json.dumps(value, ensure_ascii=False)


def plain_value(value: object) -> JsonValue:
    match _unwrap(value):
        case str() as text if _URL_PASSWORD.search(text):
            raise HiddenDefault("Default hidden: contains a password, use SecretStr")
        case None | bool() | int() | float() | str() as scalar:
            return scalar
        case BaseModel() as model:
            return _model(model)
        case Mapping() as items:
            return {
                value_text(plain_value(key)): plain_value(item)
                for key, item in items.items()
            }
        case Set() as items:
            return sorted(map(plain_value, items), key=json.dumps)
        case Sequence() as items if not isinstance(items, (bytes, bytearray)):
            return [plain_value(item) for item in items]
        case other:
            return _object(other)


def _unwrap(value: object) -> object:
    match value:
        case Enum():
            return _unwrap(value.value)
        case RootModel():
            return _unwrap(value.root)
        case PurePath():
            return value.as_posix()
        case _:
            return value


def _model(value: BaseModel) -> JsonValue:
    result: dict[str, JsonValue] = {}
    for variable in environment_fields(type(value)):
        name, field = variable.attribute, variable.field
        hidden = not field.repr or is_secret(field.annotation)
        if name not in value.model_fields_set and (hidden or field.default_factory):
            continue
        if hidden:
            raise HiddenDefault
        result[(*variable.aliases, name)[0]] = plain_value(getattr(value, name))
    return result


def _object(value: object) -> JsonValue:
    if isinstance(value, _SECRETS):
        raise HiddenDefault
    if is_dataclass(value):
        members = fields(value)
        if not all(member.repr for member in members):
            raise HiddenDefault
        return {
            member.name: plain_value(getattr(value, member.name)) for member in members
        }
    try:
        plain = to_jsonable_python(value)
    except ValueError:
        raise HiddenDefault from None
    if not isinstance(plain, (str, int, float)):
        raise HiddenDefault
    return plain_value(plain)
