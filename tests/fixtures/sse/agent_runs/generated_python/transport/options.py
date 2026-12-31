from enum import Enum
from functools import cache
from typing import Any

import httpx
from pydantic import TypeAdapter

Response = httpx.Response


class Unset(Enum):
    VALUE = 0


UNSET = Unset.VALUE
DEFAULT = UNSET
type Timeout = float | httpx.Timeout | Unset | None


@cache
def adapter(annotation: Any) -> TypeAdapter[Any]:
    return TypeAdapter(annotation)


def parameter(annotation: Any, value: object) -> object:
    if value is None:
        return None
    codec = adapter(annotation)
    return codec.dump_python(codec.validate_python(value), mode="json")
