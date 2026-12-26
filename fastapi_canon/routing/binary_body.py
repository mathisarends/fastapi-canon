from collections.abc import AsyncIterator
from copy import copy
from dataclasses import dataclass
from typing import Annotated, Any, NamedTuple, TypeAliasType, get_args, get_origin

from fastapi import Request

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.media_types import normalize_media_type


@dataclass(frozen=True, slots=True)
class BinaryBody:
    media_type: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "media_type", normalize_media_type(self.media_type))


class BinaryBodyParameter(NamedTuple):
    name: str
    marker: BinaryBody
    streams: bool


def unwrap_annotation(hint: Any) -> tuple[Any, tuple[object, ...]]:
    metadata: tuple[object, ...] = ()
    while True:
        if isinstance(hint, TypeAliasType):
            hint = hint.__value__
        elif get_origin(hint) is Annotated:
            hint, *declared = get_args(hint)
            metadata = (*declared, *metadata)
        else:
            return hint, metadata


def require_body_limit(
    path: str, body: BinaryBodyParameter, max_body_size: int | None
) -> None:
    if body.streams or max_body_size is not None:
        return
    raise ConfigurationError(
        f"Route {path!r}: BinaryBody on bytes reads the whole body into memory. "
        "Set max_body_size= on the route or its router, or use AsyncIterator[bytes]"
    )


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


async def request_bytes(request: Request) -> bytes:
    return await request.body()
