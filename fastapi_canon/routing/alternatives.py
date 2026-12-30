import inspect
from typing import Annotated, get_type_hints

from fastapi import Depends
from starlette.requests import HTTPConnection

from fastapi_canon.error import AnyError
from fastapi_canon.errors import ConfigurationError

from .decisions import choose
from .injection import gate_scope, injected_dependency, injected_resolver
from .inputs import input_validator
from .steps import (
    AlternativeDependency,
    AuthenticationDependency,
    Branch,
    Candidate,
    GateStep,
    outputs,
)


def alternative(
    name: str,
    branches: tuple[tuple[GateStep, ...], tuple[GateStep, ...]],
    errors: tuple[AnyError, ...],
) -> GateStep:
    parameters: dict[str, inspect.Parameter] = {}
    services: dict[type, None] = {}
    left = _compile(branches[0], parameters, services)
    right = _compile(branches[1], parameters, services)

    fields = inspect.Signature(tuple(parameters.values()))

    async def arguments(**inputs: object) -> inspect.BoundArguments:
        return fields.bind(**inputs)

    arguments.__name__ = arguments.__qualname__ = name
    arguments.__annotations__ = {p.name: p.annotation for p in parameters.values()}
    arguments.__dict__["__signature__"] = fields

    async def admit(
        connection: HTTPConnection,
        _valid: Annotated[None, Depends(input_validator(arguments))],
        inputs: Annotated[inspect.BoundArguments, Depends(arguments)],
        **_services: object,
    ) -> None:
        async def resolve(service: type) -> object:
            return await injected_resolver(service)(connection)

        scope = gate_scope(connection)
        await choose(dependency, inputs.arguments, scope, scope=scope, resolve=resolve)

    signature = inspect.signature(admit)
    admit.__dict__["__signature__"] = signature.replace(
        parameters=[
            *(p for p in signature.parameters.values() if p.kind is not p.VAR_KEYWORD),
            *(_deferred(index, item) for index, item in enumerate(services)),
        ]
    )
    dependency = AlternativeDependency(
        dependency=admit,
        source=arguments,
        branches=(left, right),
        guaranteed=_supplied(left) & _supplied(right),
        services=tuple(services),
    )
    return GateStep(dependency, arguments, raises=errors)


def _deferred(index: int, service: type) -> inspect.Parameter:
    async def marker() -> None:
        return None

    marker.__dict__["__canon_injected_dependency__"] = service
    return inspect.Parameter(
        f"service_{index}",
        inspect.Parameter.KEYWORD_ONLY,
        default=Depends(marker),
    )


def _supplied(branch: Branch) -> frozenset[type]:
    supplied: set[type] = set()
    for item in branch:
        supplied.update(outputs(item.step.dependency))
    return frozenset(supplied)


def _compile(
    steps: tuple[GateStep, ...],
    parameters: dict[str, inspect.Parameter],
    services: dict[type, None],
) -> Branch:
    items = []
    supplied: set[type] = set()
    for step in steps:
        item = _candidate(step, parameters)
        items.append(item)
        required = tuple(service for _, service in item.injected)
        if isinstance(step.dependency, AlternativeDependency):
            required = step.dependency.services
        services.update(dict.fromkeys(t for t in required if t not in supplied))
        supplied.update(outputs(step.dependency))
    return tuple(items)


def _candidate(step: GateStep, parameters: dict[str, inspect.Parameter]) -> Candidate:
    arguments = []
    injected = []
    connection = None
    hints = get_type_hints(step.check, include_extras=True)
    auth = (
        step.dependency
        if isinstance(step.dependency, AuthenticationDependency)
        else None
    )
    for name, param in inspect.signature(step.check).parameters.items():
        hint = hints.get(name, param.annotation)
        service = injected_dependency(hint)
        if service is not None:
            injected.append((name, service))
        elif hint is HTTPConnection:
            connection = name
        elif auth is not None and auth.bearer is not None and name == auth.bearer.name:
            continue
        else:
            field = param.replace(kind=inspect.Parameter.KEYWORD_ONLY, annotation=hint)
            if parameters.setdefault(name, field) != field:
                raise ConfigurationError(
                    f"Gate alternatives disagree on parameter {name!r}"
                )
            arguments.append(name)
    return Candidate(step, tuple(arguments), tuple(injected), connection)
