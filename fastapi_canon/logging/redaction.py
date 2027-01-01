from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import fields, is_dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic import BaseModel, SecretBytes, SecretStr

from .literals import REDACTED, MaskKnownSecrets, SecretSource, supplied_secrets
from .names import SecretNames
from .text import TextMask

if TYPE_CHECKING:
    from structlog.typing import EventDict, WrappedLogger

_MAX_DEPTH = 32
_FLAG_TYPES = (bool, float, type(None))


class MaskSecrets:
    def __init__(
        self,
        names: SecretNames,
        patterns: Sequence[re.Pattern[str]],
        secrets: Sequence[SecretStr | SecretBytes | None],
        *,
        source: SecretSource | None,
    ) -> None:
        self._names = names
        self._patterns = patterns
        self._secrets = secrets
        self._source = source
        self._mask: _EventMask | None = None

    def __call__(
        self, _logger: WrappedLogger, _method: str, event: EventDict
    ) -> EventDict:
        try:
            supplied = supplied_secrets(self._source)
            mask = self._mask
            if mask is None or not mask.current(supplied):
                known = MaskKnownSecrets(self._secrets, supplied)
                mask = _EventMask(self._names, known, self._patterns)
                self._mask = mask
        except Exception:  # noqa: BLE001 -- A failed secret source must not expose the original event.
            return {"event": REDACTED}
        return mask(event)


class _EventMask:
    def __init__(
        self,
        names: SecretNames,
        known: MaskKnownSecrets,
        patterns: Sequence[re.Pattern[str]],
    ) -> None:
        self._names = names
        self._known = known
        self._text = TextMask(names, known, patterns)

    def __call__(self, event: EventDict) -> EventDict:
        return self._mapping(event, (id(event),))

    def current(self, supplied: frozenset[SecretStr | SecretBytes]) -> bool:
        return self._known.current(supplied)

    def _mapping(
        self, items: Mapping[Any, object], parents: tuple[int, ...]
    ) -> EventDict:
        result: EventDict = {}
        for key, value in items.items():
            name = _name(key)
            result[self._text(name)] = self._field(name, value, parents)
        return result

    def _field(self, name: str, value: object, parents: tuple[int, ...]) -> object:
        if self._names.secret(name) and (
            not isinstance(value, _FLAG_TYPES) or self._names.exact(name)
        ):
            return REDACTED
        return self._value(value, parents)

    def _value(self, value: object, parents: tuple[int, ...]) -> object:
        try:
            return self._masked(value, parents)
        except Exception:  # noqa: BLE001 -- Application objects can raise anything.
            return _unreadable(value)

    def _masked(self, value: object, parents: tuple[int, ...]) -> object:  # noqa: C901, PLR0911 -- one branch per value type
        match value:
            case str():
                return self._text(value)
            case None | bool():
                return value
            case int() | float():
                text = str(value)
                return value if self._known(text) == text else REDACTED
            case SecretStr() | SecretBytes():
                return REDACTED
            case _ if id(value) in parents or len(parents) >= _MAX_DEPTH:
                return REDACTED
            case UUID():
                return self._known(str(value))
            case Mapping():
                return self._mapping(value, (*parents, id(value)))
            case tuple():
                return self._tuple(value, (*parents, id(value)))
            case list():
                nested = (*parents, id(value))
                return [self._value(item, nested) for item in value]
            case BaseModel() if type(value).__repr__ is BaseModel.__repr__:
                return self._mapping(dict(value.__repr_args__()), (*parents, id(value)))
            case _ if (
                is_dataclass(value)
                and not isinstance(value, type)
                and hasattr(type(value).__repr__, "__wrapped__")
            ):
                shown = {
                    field.name: getattr(value, field.name)
                    for field in fields(value)
                    if field.repr
                }
                return self._mapping(shown, (*parents, id(value)))
            case _:
                return self._text(repr(value))

    def _tuple(
        self, items: tuple[object, ...], parents: tuple[int, ...]
    ) -> list[object]:
        names = getattr(items, "_fields", None)
        if names is not None:
            return [
                self._field(name, item, parents)
                for name, item in zip(names, items, strict=True)
            ]
        match items:
            case (str() | bytes() as key, item):
                name = _name(key)
                return [self._text(name), self._field(name, item, parents)]
            case _:
                return [self._value(item, parents) for item in items]


def _name(key: object) -> str:
    try:
        return key.decode(errors="replace") if isinstance(key, bytes) else str(key)
    except Exception:  # noqa: BLE001 -- Application objects can raise anything.
        return _unreadable(key)


def _unreadable(value: object) -> str:
    return f"<unreadable {type(value).__name__}>"
