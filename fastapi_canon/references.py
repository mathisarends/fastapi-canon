from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import cast

from .errors import ConfigurationError


@dataclass(frozen=True, slots=True)
class FieldRef:
    model: type[object]
    name: str

    @property
    def label(self) -> str:
        return f"{self.model.__qualname__}.{self.name}"


type ReadSetting = Callable[[FieldRef], object]


class _Fields:
    def __init__(self, model: type[object]) -> None:
        self._model = model

    def __getattr__(self, name: str) -> FieldRef:
        return FieldRef(self._model, name)


def ref[T](model: type[T]) -> T:
    if not isinstance(model, type):
        raise ConfigurationError("ref() requires a settings type")
    return cast(T, _Fields(model))


def field_references(values: Iterable[object]) -> tuple[FieldRef, ...]:
    return tuple(value for value in values if isinstance(value, FieldRef))


def setting_value(option: object, read: ReadSetting) -> object:
    return read(option) if isinstance(option, FieldRef) else option
