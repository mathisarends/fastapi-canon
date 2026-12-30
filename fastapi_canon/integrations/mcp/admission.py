from collections.abc import Callable, Mapping, Sequence
from contextlib import AsyncExitStack
from typing import Annotated, Any, get_args, get_origin, get_type_hints

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError

from fastapi_canon.dependency_graph import (
    DependencyNode,
    call_node,
    dependencies_node,
    dependency_stacks,
)
from fastapi_canon.errors import CanonError, ConfigurationError
from fastapi_canon.routing import (
    ADMISSION,
    GateScope,
    GateStep,
    gate_scope,
    injected_services,
    supplied_types,
    unbound_inputs,
)


class GateInputError(CanonError):
    def __init__(self, errors: Sequence[Any]) -> None:
        super().__init__("The request does not satisfy the inputs of a gate")
        self.errors = tuple(errors)


class GateAdmission:
    def __init__(
        self,
        steps: Sequence[GateStep],
        arguments: Mapping[str, Any],
        *,
        operation: str,
    ) -> None:
        self._graph = _gate_graph(steps, arguments, operation=operation)
        self._arguments = frozenset(arguments)
        self.supplied = supplied_types(
            (step.dependency for step in steps), operation=operation
        )

    @property
    def services(self) -> tuple[Any, ...]:
        return tuple(
            service
            for service in injected_services(self._graph)
            if service not in self.supplied
        )

    async def __call__(
        self, connection: Request, arguments: Mapping[str, Any]
    ) -> GateScope:
        connection.scope["path_params"] = {
            name: value
            for name, value in arguments.items()
            if name in self._arguments and value is not None
        }
        try:
            resolved = await self._graph.resolve(connection)
        except RequestValidationError as invalid:
            raise GateInputError(invalid.errors()) from invalid
        if resolved.errors:
            raise GateInputError(resolved.errors)
        return gate_scope(connection)


def admission_request(request: Request, app: FastAPI, stack: AsyncExitStack) -> Request:
    scope = dict(request.scope)
    scope.update(
        {
            "app": app,
            "path_params": {},
            "state": dict(scope.get("state") or {}),
            **dependency_stacks(stack),
            ADMISSION: stack,
        }
    )
    return Request(scope)


def _gate_graph(
    steps: Sequence[GateStep], arguments: Mapping[str, Any], *, operation: str
) -> DependencyNode:
    path = "".join(f"/{{{name}}}" for name in arguments)
    for step in steps:
        _validate_inputs(step.check, arguments, path=path, operation=operation)
    return dependencies_node((step.dependency for step in steps), path=path)


def _validate_inputs(
    check: Callable[..., object],
    arguments: Mapping[str, Any],
    *,
    path: str,
    operation: str,
) -> None:
    name = getattr(check, "__name__", type(check).__name__)
    try:
        unbound = unbound_inputs(check, path)
        bound = call_node(check, path=path).path_names
    except AssertionError as error:
        raise ConfigurationError(
            f"Gate {name!r} for {operation} cannot bind its inputs: {error}"
        ) from error
    if unbound:
        raise ConfigurationError(
            f"Gate {name!r} for {operation} cannot bind {unbound[0]!r}. "
            "Use a matching argument, Header(), Cookie(), Inject[T] or an "
            "explicit dependency."
        )
    hints = get_type_hints(check, include_extras=True)
    for parameter in bound:
        expected = _base_type(hints.get(parameter))
        declared = _base_type(arguments[parameter])
        if expected != declared:
            raise ConfigurationError(
                f"Gate {name!r} for {operation} reads {parameter!r} as "
                f"{_type_name(expected)}, but the operation declares "
                f"{_type_name(declared)}"
            )


def _base_type(annotation: Any) -> Any:
    return (
        get_args(annotation)[0] if get_origin(annotation) is Annotated else annotation
    )


def _type_name(annotation: Any) -> str:
    return str(getattr(annotation, "__name__", annotation))
