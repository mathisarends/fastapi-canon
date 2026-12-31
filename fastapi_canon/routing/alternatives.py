import inspect
from collections.abc import Callable, Iterator
from typing import Annotated, get_type_hints

from fastapi import Depends
from fastapi.params import Depends as Dependency
from fastapi.security.base import SecurityBase
from starlette.requests import HTTPConnection

from fastapi_canon.dependency_graph import DependencyNode
from fastapi_canon.error import AnyError
from fastapi_canon.errors import ConfigurationError

from .decisions import choose
from .injection import (
    gate_scope,
    injected_dependency,
    injected_resolver,
    injected_resolver_dependency,
)
from .inputs import (
    branch_dependencies,
    declared_queries,
    deferred_input,
    input_validator,
    same_input,
)
from .steps import (
    AlternativeDependency,
    AuthenticationDependency,
    Branch,
    Candidate,
    GateStep,
    constituent_dependencies,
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

    fields = inspect.Signature(
        tuple(p for p in parameters.values() if not deferred_input(p))
    )

    async def arguments(**inputs: object) -> inspect.BoundArguments:
        return fields.bind(**inputs)

    arguments.__name__ = arguments.__qualname__ = name
    arguments.__annotations__ = {p.name: p.annotation for p in parameters.values()}
    arguments.__dict__["__signature__"] = fields

    async def declared(**inputs: object) -> None:
        pass

    declared.__name__ = declared.__qualname__ = name
    declared.__annotations__ = arguments.__annotations__
    declared.__dict__["__signature__"] = inspect.Signature(tuple(parameters.values()))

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
            *_security(left, right),
            *_contract(left, right),
        ]
    )
    dependency = AlternativeDependency(
        dependency=admit,
        source=declared,
        branches=(*_branches(left), *_branches(right)),
        guaranteed=_supplied(left) & _supplied(right),
        services=tuple(services),
    )
    return GateStep(dependency, declared, raises=errors)


def _branches(branch: Branch) -> tuple[Branch, ...]:
    if len(branch) == 1:
        dependency = branch[0].step.dependency
        if isinstance(dependency, AlternativeDependency):
            return dependency.branches
    return (branch,)


class _Scheme(SecurityBase):
    def __init__(self, scheme: SecurityBase) -> None:
        self.model = scheme.model
        self.scheme_name = scheme.scheme_name

    async def __call__(self) -> None:
        pass


def _contract(left: Branch, right: Branch) -> list[inspect.Parameter]:
    fields: list[Dependency] = []
    nodes = (*_branch_nodes(left, optional=False), *_branch_nodes(right, optional=True))
    for node, optional in nodes:
        scheme: object = node.call
        if isinstance(scheme, SecurityBase):
            fields.append(Depends(_Scheme(scheme)))
        queries: frozenset[str] = (
            declared_queries(node.call)
            if node.call and node.query_names
            else frozenset()
        )
        request = tuple(node.contract_inputs(optional=optional, queries=queries))
        if request:
            fields.append(Depends(_request_fields(request)))
    return [
        inspect.Parameter(
            f"contract_{index}", inspect.Parameter.KEYWORD_ONLY, default=field
        )
        for index, field in enumerate(fields)
    ]


def _branch_nodes(
    branch: Branch, *, optional: bool
) -> Iterator[tuple[DependencyNode, bool]]:
    for index, item in enumerate(branch):
        dependency = item.step.dependency
        conditional = optional or index > 0
        if isinstance(dependency, AlternativeDependency):
            for position, nested in enumerate(dependency.branches):
                yield from _branch_nodes(nested, optional=conditional or position > 0)
        elif item.dependencies is not None:
            for node in item.dependencies.graph.walk():
                yield node, conditional


def _request_fields(parameters: tuple[inspect.Parameter, ...]) -> Callable[..., object]:
    async def marker(**_inputs: object) -> None:
        pass

    marker.__dict__["__signature__"] = inspect.Signature(parameters)
    return marker


def _security(left: Branch, right: Branch) -> tuple[inspect.Parameter, ...]:
    dependencies = constituent_dependencies(
        item.step.dependency for item in (*left, *right)
    )
    schemes = {
        dep.credential.scheme_name: dep.credential
        for dep in dependencies
        if isinstance(dep, AuthenticationDependency) and dep.credential is not None
    }
    return tuple(
        inspect.Parameter(
            f"credential_{index}",
            inspect.Parameter.KEYWORD_ONLY,
            default=Depends(_Scheme(schemes[name])),
        )
        for index, name in enumerate(sorted(schemes))
    )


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
        required = _requirements(item)
        services.update(dict.fromkeys(t for t in required if t not in supplied))
        supplied.update(outputs(step.dependency))
    return tuple(items)


def _requirements(item: Candidate) -> tuple[type, ...]:
    dependency = item.step.dependency
    if isinstance(dependency, AlternativeDependency):
        return dependency.services
    services = [service for _, service in item.injected]
    if item.dependencies is not None:
        for node in item.dependencies.graph.walk():
            service = injected_resolver_dependency(node.call)
            if service is not None:
                services.append(service)
    return tuple(services)


def _candidate(step: GateStep, parameters: dict[str, inspect.Parameter]) -> Candidate:
    arguments = []
    deferred = []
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
        elif (
            auth is not None
            and auth.credential is not None
            and name == auth.credential.name
        ):
            continue
        else:
            field = param.replace(kind=inspect.Parameter.KEYWORD_ONLY, annotation=hint)
            if not same_input(parameters.setdefault(name, field), field):
                raise ConfigurationError(
                    f"Gate alternatives disagree on parameter {name!r}"
                )
            if deferred_input(field):
                deferred.append(field)
            else:
                arguments.append(name)
    return Candidate(
        step,
        tuple(arguments),
        tuple(injected),
        connection,
        branch_dependencies(deferred),
    )
