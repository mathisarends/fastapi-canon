from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import NamedTuple, Self, cast

from .error.contracts import SUCCESS_EXTENSION
from .error.error import freeze_json_mapping, validate_header_name
from .error.types import (
    JsonValue,
    OpenAPIHeader,
    OpenAPIResponse,
    OpenAPIResponses,
)
from .errors import ConfigurationError, ResponseConfigurationError
from .media_types import normalize_media_type

type ResponseHeaders = Sequence[str] | Mapping[str, OpenAPIHeader]

_NO_CONTENT_STATUSES = frozenset({204, 304})


@dataclass(frozen=True, slots=True, init=False)
class CanonResponse:
    status: int
    media_type: str | None
    schema: Mapping[str, JsonValue] | None = field(repr=False)
    description: str
    headers: Mapping[str, OpenAPIHeader] = field(repr=False)

    def __init__(
        self,
        *,
        media_type: str | None,
        status: int = 200,
        schema: Mapping[str, JsonValue] | None = None,
        description: str = "Successful response",
        headers: ResponseHeaders = (),
    ) -> None:
        normalized_status = _validate_status(status)
        normalized_description = _validate_description(description)
        try:
            normalized_media_type = _response_media_type(media_type)
            normalized_schema = _normalize_schema(schema)
            normalized_headers = _normalize_headers(headers)
        except ConfigurationError as error:
            raise ResponseConfigurationError(str(error)) from error
        _validate_content(normalized_media_type, normalized_schema, status)

        object.__setattr__(self, "status", normalized_status)
        object.__setattr__(self, "media_type", normalized_media_type)
        object.__setattr__(self, "schema", normalized_schema)
        object.__setattr__(self, "description", normalized_description)
        object.__setattr__(self, "headers", normalized_headers)

    @classmethod
    def json(
        cls,
        schema: Mapping[str, JsonValue] | None = None,
        *,
        status: int = 200,
        description: str = "JSON response",
        headers: ResponseHeaders = (),
    ) -> Self:
        return cls(
            status=status,
            media_type="application/json",
            schema=schema,
            description=description,
            headers=headers,
        )

    @classmethod
    def empty(
        cls,
        *,
        status: int = 204,
        description: str = "No content",
        headers: ResponseHeaders = (),
    ) -> Self:
        return cls(
            status=status,
            media_type=None,
            description=description,
            headers=headers,
        )

    @classmethod
    def stream(
        cls,
        media_type: str,
        *,
        status: int = 200,
        description: str = "Streaming response",
        headers: ResponseHeaders = (),
    ) -> Self:
        return cls(
            status=status,
            media_type=media_type,
            schema={"type": "string"},
            description=description,
            headers=headers,
        )

    @classmethod
    def binary(
        cls,
        media_type: str,
        *,
        status: int = 200,
        description: str = "Binary response",
        headers: ResponseHeaders = (),
    ) -> Self:
        return cls(
            status=status,
            media_type=media_type,
            schema={"type": "string", "format": "binary"},
            description=description,
            headers=headers,
        )

    @classmethod
    def sse(
        cls,
        *,
        status: int = 200,
        schema: Mapping[str, JsonValue] | None = None,
        description: str = "Server-sent event stream",
        headers: ResponseHeaders = (),
    ) -> Self:
        return cls(
            status=status,
            media_type="text/event-stream",
            schema={"type": "string"} if schema is None else schema,
            description=description,
            headers=headers,
        )

    def as_openapi(self) -> OpenAPIResponse:
        result: OpenAPIResponse = {"description": self.description}
        if self.media_type is not None:
            schema = _thaw(self.schema) if self.schema is not None else {}
            result["content"] = {self.media_type: {"schema": schema}}
        if self.headers:
            result["headers"] = {
                name: _thaw(definition) for name, definition in self.headers.items()
            }
        return result

    def responses(self) -> OpenAPIResponses:
        response = self.as_openapi()
        response[SUCCESS_EXTENSION] = self.media_type or ""
        return {self.status: response}


def _validate_status(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 200 <= value <= 399:
        msg = "response status must be an integer between 200 and 399"
        raise ResponseConfigurationError(msg)
    return value


def _validate_description(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or "\r" in value
        or "\n" in value
    ):
        msg = "response description must be a non-empty, single-line string"
        raise ResponseConfigurationError(msg)
    return value


def _response_media_type(value: str | None) -> str | None:
    return None if value is None else normalize_media_type(value)


def _normalize_schema(
    value: Mapping[str, JsonValue] | None,
) -> Mapping[str, JsonValue] | None:
    raw_value: object = value
    if raw_value is None:
        return None
    if not isinstance(raw_value, Mapping):
        msg = "schema must be a mapping or None"
        raise ConfigurationError(msg)
    return freeze_json_mapping(raw_value, path="response schema")


def _normalize_headers(value: ResponseHeaders) -> Mapping[str, OpenAPIHeader]:
    raw_value: object = value
    if isinstance(raw_value, str) or not isinstance(raw_value, Mapping | Sequence):
        msg = "response headers must be a sequence of names or a mapping"
        raise ConfigurationError(msg)

    definitions: dict[str, OpenAPIHeader] = {}
    items: Sequence[_HeaderEntry]
    if isinstance(raw_value, Mapping):
        items = tuple(_HeaderEntry(*item) for item in raw_value.items())
    else:
        items = tuple(
            _HeaderEntry(name, {"schema": {"type": "string"}}) for name in raw_value
        )

    seen: set[str] = set()
    for name, definition in items:
        header_name = validate_header_name(name, path="response headers")
        normalized_name = header_name.lower()
        if normalized_name in seen:
            msg = f"response headers contain duplicate name {header_name!r}"
            raise ConfigurationError(msg)
        seen.add(normalized_name)
        if not isinstance(definition, Mapping):
            msg = f"response header {header_name!r} must be a mapping"
            raise ConfigurationError(msg)
        definitions[header_name] = freeze_json_mapping(
            definition,
            path=f"response headers.{header_name}",
        )
    return MappingProxyType(definitions)


def _thaw(value: object) -> JsonValue:
    match value:
        case Mapping():
            return {str(key): _thaw(item) for key, item in value.items()}
        case tuple():
            return [_thaw(item) for item in value]
        case _:
            return cast(JsonValue, value)


def _validate_content(
    media_type: str | None, schema: Mapping[str, JsonValue] | None, status: int
) -> None:
    if media_type is None and schema is not None:
        msg = "schema requires a media_type"
        raise ResponseConfigurationError(msg)
    if media_type is not None and status in _NO_CONTENT_STATUSES:
        msg = f"status {status} must not define response content"
        raise ResponseConfigurationError(msg)


class _HeaderEntry(NamedTuple):
    name: object
    definition: object
