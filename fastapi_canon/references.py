from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, fields, is_dataclass
from functools import partial
from types import ModuleType
from typing import Any, cast

from .errors import ConfigurationError


@dataclass(frozen=True, slots=True)
class FieldRef:
    model: type[object]
    name: str

    @property
    def label(self) -> str:
        return f"{self.model.__qualname__}.{self.name}"


type ReadSetting = Callable[[FieldRef], object]

_COLLECTIONS = (list, tuple, set, frozenset)


class _Fields:
    def __init__(self, model: type[object]) -> None:
        self._model = model

    def __getattr__(self, name: str) -> FieldRef:
        return FieldRef(self._model, name)


def ref[T](model: type[T]) -> T:
    if not isinstance(model, type):
        raise ConfigurationError("ref() requires a settings type")
    return cast(T, _Fields(model))


def nested_setting_value(value: Any, read: ReadSetting) -> Any:
    if not nested_references(value):
        return value
    resolve = partial(nested_setting_value, read=read)
    match value:
        case dict():
            return {resolve(key): resolve(item) for key, item in value.items()}
        case list() | tuple() | set() | frozenset():
            return type(value)(map(resolve, value))
        case _:
            return setting_value(value, read)


def nested_references(value: object) -> tuple[FieldRef, ...]:
    return field_references(_leaves((value,)))


def field_references(values: Iterable[object]) -> tuple[FieldRef, ...]:
    return tuple(value for value in values if isinstance(value, FieldRef))


def setting_value(option: object, read: ReadSetting) -> object:
    return read(option) if isinstance(option, FieldRef) else option


def unresolvable_references(value: object) -> Iterator[str]:
    for leaf in _leaves((value,)):
        if isinstance(leaf, _Fields):
            yield _model_label(leaf)
            continue
        for held in _leaves(_held_values(leaf)):
            match held:
                case FieldRef():
                    yield held.label
                case _Fields():
                    yield _model_label(held)


def _model_label(fields_of: _Fields) -> str:
    return f"ref({fields_of._model.__qualname__})"


def _leaves(values: Iterable[object]) -> Iterator[object]:
    pending = deque(values)
    seen: set[int] = set()
    while pending:
        value = pending.popleft()
        if type(value) is not dict and type(value) not in _COLLECTIONS:
            yield value
            continue
        if id(value) in seen:
            continue
        seen.add(id(value))
        pending.extend(cast(Iterable[object], value))
        if isinstance(value, dict):
            pending.extend(value.values())


def _held_values(value: object) -> Iterator[object]:
    if isinstance(value, type | ModuleType):
        return
    if isinstance(value, partial):
        yield from (value.args, value.keywords)
    if isinstance(value, dict):
        yield from value.items()
    elif isinstance(value, (*_COLLECTIONS, deque)):
        yield from value
    if is_dataclass(value):
        yield from (getattr(value, field.name, None) for field in fields(value))
    yield from getattr(value, "__dict__", {}).values()
