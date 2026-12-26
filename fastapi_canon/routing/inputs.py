from collections.abc import Awaitable, Callable, Iterator
from typing import Annotated, Any, TypeAliasType, get_args, get_origin

from fastapi import WebSocket
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import (  # noqa: TID251 -- FastAPI has no public API for its dependency graph
    get_dependant,
    get_typed_signature,
    request_params_to_args,
)
from fastapi.exceptions import RequestValidationError, WebSocketRequestValidationError
from fastapi.params import Query
from starlette.requests import HTTPConnection

from fastapi_canon.traversal import iter_dependants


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
