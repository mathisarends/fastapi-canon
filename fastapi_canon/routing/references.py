from dataclasses import dataclass
from typing import cast

from fastapi_canon.errors import ConfigurationError


@dataclass(frozen=True, slots=True)
class FieldRef:
    model: type[object]
    name: str

    @property
    def label(self) -> str:
        return f"{self.model.__qualname__}.{self.name}"


class _Fields:
    def __init__(self, model: type[object]) -> None:
        self._model = model

    def __getattr__(self, name: str) -> FieldRef:
        return FieldRef(self._model, name)


def ref[T](model: type[T]) -> T:
    if not isinstance(model, type):
        raise ConfigurationError("ref() requires a settings type")
    return cast(T, _Fields(model))
