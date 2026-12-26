from collections.abc import Callable, Sequence
from functools import wraps
from types import FunctionType
from typing import Any

from fastapi.routing import APIRoute
from starlette.routing import get_name

from fastapi_canon.error import AnyError
from fastapi_canon.error.error import Error
from fastapi_canon.error.validation import unique_instances
from fastapi_canon.errors import ConfigurationError, ErrorConfigurationError
from fastapi_canon.validation import is_operation_name, operation_name_error


def normalize_raises(
    values: Sequence[AnyError],
    *,
    parameter: str,
) -> tuple[AnyError, ...]:
    raw_values: object = values
    if isinstance(raw_values, str) or not isinstance(raw_values, Sequence):
        msg = f"{parameter} must be a sequence of Error instances"
        raise ErrorConfigurationError(msg)
    return tuple(unique_instances(values, Error, parameter=parameter))


def keyword_decorator[**P, R](
    operation: str, *, method: bool = True
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(factory: Callable[P, R]) -> Callable[P, R]:
        @wraps(factory)
        def checked(*args: P.args, **kwargs: P.kwargs) -> R:
            positional = args[1:] if method else args
            if positional:
                match positional[0]:
                    case FunctionType() as function:
                        options = ", ".join(f"{key}=..." for key in kwargs)
                        call = f"{operation}({options})"
                        raise ConfigurationError(
                            f"Use @{call} or {call}({function.__name__})."
                        )
                    case str() as name if operation.startswith("router."):
                        raise ConfigurationError(f"Use @{operation}(name={name!r}).")
                    case _:
                        raise ConfigurationError(
                            f"Use @{operation}() with keyword arguments."
                        )
            return factory(*args, **kwargs)

        return checked

    return decorate


def local_operation_name(route: Any) -> str:
    name: str = route.name
    function = get_name(route.endpoint)
    if name == function or is_operation_name(name):
        return name
    if isinstance(route, APIRoute):
        raise ConfigurationError(
            f"Route {route.path!r}: {operation_name_error(name)}. Use summary= for a "
            "title or operation_id= for the whole name"
        )
    return function
