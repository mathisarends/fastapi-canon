from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Protocol
from urllib.parse import unquote_plus
from uuid import UUID

from pydantic import SecretBytes, SecretStr
from structlog.typing import EventDict, WrappedLogger

_REDACTED = "[REDACTED]"
_SECRET_KEYS = frozenset(
    {
        "authorization",
        "proxy_authorization",
        "cookie",
        "set_cookie",
        "password",
        "secret",
        "client_secret",
        "token",
        "api_key",
        "apikey",
        "x_api_key",
        "access_token",
        "refresh_token",
        "id_token",
        "credentials",
    }
)
_BEARER = re.compile(r"""Bearer[ \t]+[^\s,;'"]+""", re.IGNORECASE)
_QUERY = re.compile(r"""[?&]([^?&#=\s'"]+)=([^&#\s'"]*)""")


class RedactionSettings(Protocol):
    @property
    def keys(self) -> Sequence[str]:
        """Additional field names whose values are secret."""

    @property
    def query_params(self) -> Sequence[str]:
        """Additional query parameters whose values are secret."""

    @property
    def patterns(self) -> Sequence[re.Pattern[str]]:
        """Patterns whose matches are secret in any text."""


class MaskSecrets:
    def __init__(self, options: RedactionSettings) -> None:
        self._keys = _SECRET_KEYS.union(map(_normalized, options.keys))
        self._params = self._keys.union(map(_normalized, options.query_params))
        self._patterns = options.patterns

    def __call__(
        self, logger: WrappedLogger, method: str, event: EventDict
    ) -> EventDict:
        return self._mapping(event, (id(event),))

    def _mapping(
        self, fields: Mapping[str, object], parents: tuple[int, ...]
    ) -> EventDict:
        result: EventDict = {}
        for key, value in fields.items():
            name = str(key)
            if _normalized(name) in self._keys:
                result[name] = _REDACTED
            else:
                result[name] = self._value(value, parents)
        return result

    def _value(self, value: object, parents: tuple[int, ...]) -> object:
        match value:
            case str():
                return self._text(value)
            case None | int() | float():
                return value
            case SecretStr() | SecretBytes():
                return _REDACTED
            case _ if id(value) in parents or len(parents) >= 32:
                return _REDACTED
            case UUID():
                return str(value)
            case Mapping():
                return self._mapping(value, (*parents, id(value)))
            case list() | tuple():
                nested = (*parents, id(value))
                return [self._value(item, nested) for item in value]
            case _:
                return self._text(repr(value))

    def _text(self, text: str) -> str:
        text = _BEARER.sub("Bearer " + _REDACTED, text)
        if "=" in text:
            text = _QUERY.sub(self._query_value, text)
        for pattern in self._patterns:
            text = pattern.sub(_REDACTED, text)
        return text

    def _query_value(self, match: re.Match[str]) -> str:
        if _normalized(unquote_plus(match[1])) in self._params:
            return f"{match[0][0]}{match[1]}={_REDACTED}"
        return match[0]


def _normalized(key: str) -> str:
    return key.casefold().replace("-", "_")
