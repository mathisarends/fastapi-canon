import json
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Generator,
    Iterator,
    Sequence,
)
from contextlib import aclosing, contextmanager
from functools import wraps
from inspect import (
    Parameter,
    isasyncgenfunction,
    isawaitable,
    iscoroutinefunction,
    isgeneratorfunction,
    signature,
)
from logging import ERROR, WARNING
from typing import Any, get_type_hints

from fastmcp.exceptions import FastMCPError, ToolError
from mcp import MCPError

from fastapi_canon.error import AnyError, Error
from fastapi_canon.error.rendering import render_problem_payload
from fastapi_canon.error.types import JsonValue
from fastapi_canon.error.validation import unique_instances
from fastapi_canon.errors import ErrorConfigurationError

_ERRORS = "__canon_mcp_errors__"


class DeclaredToolError(ToolError):
    def __init__(self, error: AnyError, payload: dict[str, JsonValue]) -> None:
        super().__init__(
            json.dumps(payload, ensure_ascii=False),
            log_level=ERROR if error.status >= 500 else WARNING,
        )
        self.error = error
        self.payload = payload


def declared_errors(raises: Sequence[AnyError]) -> tuple[AnyError, ...]:
    errors = tuple(unique_instances(tuple(raises), Error, parameter="raises"))
    exceptions = {error.exception for error in errors}
    if len(exceptions) != len(errors):
        raise ErrorConfigurationError(
            "raises must not declare two errors for one exception class"
        )
    return errors


def map_errors(
    function: Callable[..., Any], errors: Sequence[AnyError]
) -> Callable[..., Any]:
    if not errors:
        return function
    declared = {error.exception: error for error in errors}
    wrapper = _wrapper(function, declared)
    sig = signature(function)
    annotations = {
        name: parameter.annotation
        for name, parameter in sig.parameters.items()
        if parameter.annotation is not Parameter.empty
    }
    if sig.return_annotation is not Parameter.empty:
        annotations["return"] = sig.return_annotation
    hints = get_type_hints(function, include_extras=True)
    annotations = {name: hints.get(name, value) for name, value in annotations.items()}
    wrapper.__dict__[_ERRORS] = tuple(errors)
    wrapper.__name__ = getattr(function, "__name__", type(function).__name__)
    wrapper.__annotations__ = annotations
    parameters = [
        parameter.replace(annotation=annotations.get(name, Parameter.empty))
        for name, parameter in sig.parameters.items()
    ]
    wrapper.__signature__ = sig.replace(  # type: ignore[attr-defined]  # Public inspect signature override.
        parameters=parameters,
        return_annotation=annotations.get("return", Parameter.empty),
    )
    return wrapper


def mapped_errors(handler: object) -> tuple[AnyError, ...]:
    return getattr(handler, _ERRORS, ())


def _wrapper(
    function: Callable[..., Any], errors: dict[type[Exception], AnyError]
) -> Callable[..., Any]:
    if isasyncgenfunction(function):

        @wraps(function)
        async def async_items(*args: Any, **kwargs: Any) -> AsyncGenerator[Any, None]:
            with _translated(errors):
                async with aclosing(function(*args, **kwargs)) as results:
                    async for item in results:
                        yield item

        return async_items
    if iscoroutinefunction(function):

        @wraps(function)
        async def coroutine(*args: Any, **kwargs: Any) -> Any:
            with _translated(errors):
                return await function(*args, **kwargs)

        return coroutine
    if isgeneratorfunction(function):

        @wraps(function)
        def items(*args: Any, **kwargs: Any) -> Generator[Any, Any, Any]:
            with _translated(errors):
                return (yield from function(*args, **kwargs))

        return items

    @wraps(function)
    def call(*args: Any, **kwargs: Any) -> Any:
        with _translated(errors):
            result = function(*args, **kwargs)
        return _awaited(result, errors) if isawaitable(result) else result

    return call


async def _awaited(
    result: Awaitable[Any], errors: dict[type[Exception], AnyError]
) -> Any:
    with _translated(errors):
        return await result


@contextmanager
def _translated(errors: dict[type[Exception], AnyError]) -> Iterator[None]:
    try:
        yield
    except (FastMCPError, MCPError):
        raise
    except Exception as exception:
        declared = (errors.get(base) for base in type(exception).__mro__)
        error = next((error for error in declared if error is not None), None)
        if error is None:
            raise
        raise DeclaredToolError(error, _payload(error, exception)) from exception


def _payload(error: AnyError, exception: Exception) -> dict[str, JsonValue]:
    problem = render_problem_payload(
        error,
        exception,
        type_uri=error.type or f"urn:fastapi-canon:{error.code}",
        include_status=False,
    )
    members = problem.as_dict()
    del members["type"]
    title = members.pop("title")
    code = members.pop("code")
    detail = members.pop("detail", title)
    return {"code": code, "detail": detail, **members}
