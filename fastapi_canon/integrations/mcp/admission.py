from collections.abc import Callable, Mapping, Sequence
from contextlib import AsyncExitStack
from typing import Annotated, Any, get_args, get_origin, get_type_hints

from fastapi import FastAPI, Request
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import (  # noqa: TID251 -- FastAPI has no public API for its dependency graph
    get_dependant,
    get_parameterless_sub_dependant,
    solve_dependencies,
)
from fastapi.exceptions import RequestValidationError

from fastapi_canon.errors import CanonError, ConfigurationError
from fastapi_canon.routing import (
    ADMISSION,
    GateScope,
    GateStep,
    gate_scope,
    injected_resolver_dependency,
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
        self._dependant = _gate_dependant(steps, arguments, operation=operation)
        self._arguments = frozenset(arguments)
        self.supplied = _supplied_types(steps)

    @property
    def services(self) -> tuple[Any, ...]:
        services: dict[Any, None] = {}
        pending = [self._dependant]
        while pending:
            current = pending.pop()
            pending.extend(current.dependencies)
            service = injected_resolver_dependency(current.call)
            if service is not None and service not in self.supplied:
                services[service] = None
        return tuple(services)

    async def __call__(
        self, connection: Request, arguments: Mapping[str, Any]
    ) -> GateScope:
        connection.scope["path_params"] = {
            name: value
            for name, value in arguments.items()
            if name in self._arguments and value is not None
        }
        try:
            solved = await solve_dependencies(
                request=connection,
                dependant=self._dependant,
                dependency_overrides_provider=connection.app,
                async_exit_stack=connection.scope["fastapi_inner_astack"],
                embed_body_fields=False,
            )
        except RequestValidationError as invalid:
            raise GateInputError(invalid.errors()) from invalid
        if solved.errors:
            raise GateInputError(solved.errors)
        return gate_scope(connection)


def admission_request(request: Request, app: FastAPI, stack: AsyncExitStack) -> Request:
    scope = dict(request.scope)
    scope.update(
        {
            "app": app,
            "path_params": {},
            "state": dict(scope.get("state") or {}),
            "fastapi_inner_astack": stack,
            "fastapi_function_astack": stack,
            ADMISSION: stack,
        }
    )
    return Request(scope)


def _gate_dependant(
    steps: Sequence[GateStep], arguments: Mapping[str, Any], *, operation: str
) -> Dependant:
    path = "".join(f"/{{{name}}}" for name in arguments)
    for step in steps:
        _validate_inputs(step.check, arguments, path=path, operation=operation)
    dependant = get_dependant(path=path, call=_admitted)
    dependant.dependencies.extend(
        get_parameterless_sub_dependant(depends=step.dependency, path=path)
        for step in steps
    )
    return dependant


def _supplied_types(steps: Sequence[GateStep]) -> frozenset[type]:
    return frozenset(step.value_type for step in steps if step.value_type is not None)


def _admitted() -> None:
    return None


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
        bound = get_dependant(path=path, call=check).path_params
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
    for field in bound:
        expected = _base_type(hints.get(field.name))
        declared = _base_type(arguments[field.name])
        if expected != declared:
            raise ConfigurationError(
                f"Gate {name!r} for {operation} reads {field.name!r} as "
                f"{_type_name(expected)}, but the operation declares "
                f"{_type_name(declared)}"
            )


def _base_type(annotation: Any) -> Any:
    return (
        get_args(annotation)[0] if get_origin(annotation) is Annotated else annotation
    )


def _type_name(annotation: Any) -> str:
    return str(getattr(annotation, "__name__", annotation))
