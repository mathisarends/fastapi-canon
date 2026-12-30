from collections.abc import Awaitable, Callable, Iterable, Iterator
from inspect import Parameter
from typing import Annotated, Any, TypeAliasType, get_args, get_origin

from fastapi import WebSocket
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import (  # noqa: TID251 -- FastAPI has no public API for its dependency graph
    get_dependant,
    get_typed_signature,
    request_params_to_args,
)
from fastapi.exceptions import RequestValidationError, WebSocketRequestValidationError
from fastapi.params import Body, Depends, Param, Path, Query
from starlette.requests import HTTPConnection

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.traversal import iter_dependants


def gate_arguments(
    handler: Callable[..., Any],
    checks: Iterable[Callable[..., object]],
    *,
    operation: str,
) -> tuple[Parameter, ...]:
    inputs = dict(get_typed_signature(handler).parameters)
    added = []
    for check in checks:
        for param in get_typed_signature(check).parameters.values():
            if not _is_argument(param):
                continue
            current = inputs.get(param.name)
            if current is None:
                inputs[param.name] = param
                added.append(param.replace(kind=Parameter.KEYWORD_ONLY))
            elif (
                _type(current) != _type(param)
                or current.default != param.default
                or not _is_argument(current)
            ):
                raise ConfigurationError(
                    f"Gate for {operation} reads {param.name!r} as "
                    f"{getattr(_type(param), '__name__', _type(param))}, but its type, "
                    "source or default conflicts with another declaration"
                )
    return tuple(added)


def _is_argument(param: Parameter) -> bool:
    hint = param.annotation
    if hint is Parameter.empty or (
        isinstance(_type(param), type) and issubclass(_type(param), HTTPConnection)
    ):
        return False
    metadata = get_args(hint)[1:] if get_origin(hint) is Annotated else ()
    return not any(
        isinstance(item, (Depends, Param, Body)) and not isinstance(item, Path)
        for item in (*metadata, param.default)
    )


def _type(param: Parameter) -> Any:
    hint = param.annotation
    return get_args(hint)[0] if get_origin(hint) is Annotated else hint


def declared_queries(check: Callable[..., object]) -> frozenset[str]:
    names = []
    for name, parameter in get_typed_signature(check).parameters.items():
        annotation = parameter.annotation
        while isinstance(annotation, TypeAliasType):
            annotation = annotation.__value__
        metadata = (
            get_args(annotation)[1:] if get_origin(annotation) is Annotated else ()
        )
        if any(isinstance(item, Query) for item in (*metadata, parameter.default)):
            names.append(name)
    return frozenset(names)


def input_validator(
    check: Callable[..., object],
) -> Callable[[HTTPConnection], Awaitable[None]]:
    inputs: dict[frozenset[str], Dependant] = {}

    async def validate(connection: HTTPConnection) -> None:
        names = frozenset(connection.path_params)
        if names not in inputs:
            path = "".join(f"/{{{name}}}" for name in names)
            inputs[names] = get_dependant(path=path, call=check)
        overrides = getattr(connection.app, "dependency_overrides", {})
        errors: list[Any] = []
        for dependant in iter_dependants(inputs[names], skip=overrides):
            errors.extend(_input_errors(dependant, connection))
        if not errors:
            return
        if isinstance(connection, WebSocket):
            raise WebSocketRequestValidationError(errors)
        raise RequestValidationError(errors)

    validate.__name__ = validate.__qualname__ = (
        f"inputs_{getattr(check, '__name__', type(check).__name__)}"
    )
    return validate


def _input_errors(dependant: Dependant, connection: HTTPConnection) -> Iterator[Any]:
    for expected, received in (
        (dependant.path_params, connection.path_params),
        (dependant.query_params, connection.query_params),
        (dependant.header_params, connection.headers),
        (dependant.cookie_params, connection.cookies),
    ):
        _, errors = request_params_to_args(expected, received)
        yield from errors
