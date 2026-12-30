from collections.abc import Iterator, Sequence
from typing import Any

from fastapi_canon.errors import ErrorConfigurationError

from .error import Error, ErrorDeclaration, ErrorGroup


def expand_errors(
    values: Sequence[ErrorDeclaration], *, parameter: str
) -> tuple[Error[Any], ...]:
    flat: list[Error[Any]] = []
    for value in values:
        flat.extend(value.members if isinstance(value, ErrorGroup) else (value,))
    return tuple(unique_instances(flat, Error, parameter=parameter))


def unique_instances[ItemT](
    values: Sequence[object], expected_type: type[ItemT], *, parameter: str
) -> Iterator[ItemT]:
    seen: set[int] = set()
    for index, value in enumerate(values):
        if not isinstance(value, expected_type):
            msg = f"{parameter}[{index}] must be a {expected_type.__name__} instance"
            raise ErrorConfigurationError(msg)
        identity = id(value)
        if identity not in seen:
            seen.add(identity)
            yield value
