from collections.abc import AsyncIterator
from copy import copy
from dataclasses import dataclass
from typing import Any

from fastapi import Request

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.media_types import normalize_media_type


@dataclass(frozen=True, slots=True)
class BinaryBody:
    media_type: str

    def __post_init__(self) -> None:
        normalized = normalize_media_type(self.media_type)
        if normalized is None:
            raise ConfigurationError("BinaryBody requires a media_type")
        object.__setattr__(self, "media_type", normalized)


# smelt: ignore-next[typing/untyped-dict-return] -- FastAPI openapi_extra fragment
def binary_body_openapi(
    path: str, extra: dict[str, Any] | None, media_type: str
) -> dict[str, Any]:
    result = {} if extra is None else copy(extra)
    if "requestBody" in result:
        raise ConfigurationError(
            f"Route {path!r}: BinaryBody conflicts with openapi_extra['requestBody']"
        )
    result["requestBody"] = {
        "required": True,
        "content": {media_type: {"schema": {"type": "string", "format": "binary"}}},
    }
    return result


async def request_chunks(request: Request) -> AsyncIterator[bytes]:
    return request.stream()
