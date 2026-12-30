from collections.abc import Awaitable, Callable, Iterable
from inspect import BoundArguments, Parameter, Signature
from typing import Annotated, Any, TypeAliasType, get_args, get_origin

from fastapi import Request, WebSocket
from fastapi.exceptions import RequestValidationError, WebSocketRequestValidationError
from fastapi.params import Body, Depends, Param, Path, Query
from starlette.requests import HTTPConnection

from fastapi_canon.dependency_graph import (
    DependencyCache,
    DependencyNode,
    call_node,
    call_parameters,
)
from fastapi_canon.errors import ConfigurationError

from .injection import injected_resolver_dependency
from .steps import BranchInputs, Resolve


def gate_arguments(
    handler: Callable[..., Any],
    checks: Iterable[Callable[..., object]],
    *,
    operation: str,
) -> tuple[Parameter, ...]:
    inputs = dict(call_parameters(handler))
    added = []
    for check in checks:
        for param in call_parameters(check).values():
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


def same_input(left: Parameter, right: Parameter) -> bool:
    return _parts(left) == _parts(right)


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


def _parts(param: Parameter) -> tuple[object, ...]:
    hint = param.annotation
    items = get_args(hint) if get_origin(hint) is Annotated else (hint,)
    return tuple(_field(item) for item in (*items, param.default))


def deferred_input(param: Parameter) -> bool:
    hint = param.annotation
    while isinstance(hint, TypeAliasType):
        hint = hint.__value__
    metadata = get_args(hint)[1:] if get_origin(hint) is Annotated else ()
    return any(
        isinstance(item, (Depends, Param)) and not isinstance(item, Path)
        for item in (*metadata, param.default)
    )


def _field(value: object) -> object:
    if not isinstance(value, Param):
        return value
    return (
        type(value),
        value.metadata,
        tuple(
            getattr(value, name, None)
            for name in Signature.from_callable(type(value)).parameters
        ),
    )


def branch_dependencies(parameters: list[Parameter]) -> BranchInputs | None:
    if not parameters:
        return None

    def inputs() -> None:
        pass

    fields = Signature(parameters)
    inputs.__dict__["__signature__"] = fields
    root = call_node(inputs, path="")
    graphs: dict[frozenset[str], DependencyNode] = {frozenset(): root}

    async def resolve(
        connection: HTTPConnection, service: Resolve, cache: DependencyCache
    ) -> BoundArguments:
        if not isinstance(connection, (Request, WebSocket)):
            raise ConfigurationError("Gate dependencies require a request or WebSocket")
        names = frozenset(connection.path_params)
        if names not in graphs:
            path = "".join(f"/{{{name}}}" for name in names)
            graphs[names] = call_node(inputs, path=path)
        graph = graphs[names]
        overrides = {
            node.call: _provider(service, dependency)
            for node in graph.walk()
            if node.call is not None
            and (dependency := injected_resolver_dependency(node.call)) is not None
        }
        resolved = await graph.resolve(connection, overrides=overrides, cache=cache)
        if resolved.errors:
            if isinstance(connection, WebSocket):
                raise WebSocketRequestValidationError(resolved.errors)
            raise RequestValidationError(resolved.errors)
        return fields.bind(**resolved.arguments)

    return BranchInputs(root, resolve)


def _provider(resolve: Resolve, dependency: type) -> Callable[[], Awaitable[object]]:
    async def provide() -> object:
        return await resolve(dependency)

    return provide


def declared_queries(check: Callable[..., object]) -> frozenset[str]:
    names = []
    for name, parameter in call_parameters(check).items():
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
    inputs: dict[frozenset[str], DependencyNode] = {}

    async def validate(connection: HTTPConnection) -> None:
        names = frozenset(connection.path_params)
        if names not in inputs:
            path = "".join(f"/{{{name}}}" for name in names)
            inputs[names] = call_node(check, path=path)
        overrides = getattr(connection.app, "dependency_overrides", {})
        errors = inputs[names].input_errors(connection, skip=overrides)
        if not errors:
            return
        if isinstance(connection, WebSocket):
            raise WebSocketRequestValidationError(errors)
        raise RequestValidationError(errors)

    validate.__name__ = validate.__qualname__ = (
        f"inputs_{getattr(check, '__name__', type(check).__name__)}"
    )
    return validate
