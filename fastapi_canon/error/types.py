import re
from collections.abc import Mapping
from http import HTTPStatus
from typing import NotRequired, Protocol, TypedDict
from urllib.parse import urlsplit

from pydantic import BaseModel

type JsonScalar = bool | int | float | str | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]
type OpenAPIHeader = Mapping[str, JsonValue]
type OpenAPIResponse = dict[str, JsonValue]
type OpenAPIResponses = dict[int | str, OpenAPIResponse]

ProblemSchema = TypedDict(
    "ProblemSchema",
    {
        "type": str,
        "title": str,
        "description": str,
        "properties": dict[str, JsonValue],
        "required": list[str],
        "additionalProperties": bool,
        "$defs": NotRequired[dict[str, JsonValue]],
        "examples": NotRequired[list[dict[str, JsonValue]]],
        "$id": NotRequired[str | None],
        "x-canon-problem": NotRequired[bool],
    },
)


class ControlEventSchema(TypedDict):
    type: str
    properties: dict[str, JsonValue]
    required: list[str]


class DetailRenderer[ExceptionT: Exception](Protocol):
    """Render occurrence-specific human-readable detail."""

    def __call__(self, exception: ExceptionT, /) -> str | None:
        """Return the problem detail for the exception, or None to omit it."""


class ExtensionsRenderer[ExceptionT: Exception](Protocol):
    """Render typed or JSON-native Problem Details extension members."""

    def __call__(self, exception: ExceptionT, /) -> Mapping[str, JsonValue] | BaseModel:
        """Return the extension members for the exception."""


class HeadersRenderer[ExceptionT: Exception](Protocol):
    """Render response headers for an error occurrence."""

    def __call__(self, exception: ExceptionT, /) -> Mapping[str, str]:
        """Return the response headers for the exception."""


type Detail[ExceptionT: Exception] = str | DetailRenderer[ExceptionT] | None
type Extensions[ExceptionT: Exception] = (
    Mapping[str, JsonValue] | ExtensionsRenderer[ExceptionT] | None
)
type Headers[ExceptionT: Exception] = (
    Mapping[str, str] | HeadersRenderer[ExceptionT] | None
)

CODE_PATTERN = re.compile(r"^[a-z][a-z0-9_]{2,}$")


def http_problem_title(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "HTTP Error"


def is_absolute_uri(value: str) -> bool:
    if not value or any(character.isspace() for character in value):
        return False

    try:
        parsed = urlsplit(value)
    except ValueError:
        return False

    if not parsed.scheme or parsed.fragment:
        return False
    return not (parsed.scheme in {"http", "https"} and not parsed.netloc)


def is_uri_reference(value: str) -> bool:
    if not value or any(character.isspace() for character in value):
        return False
    try:
        urlsplit(value)
    except ValueError:
        return False
    return True
