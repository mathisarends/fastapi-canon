import inspect
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Iterable,
    Sequence,
)
from dataclasses import dataclass
from functools import partial
from math import isfinite
from time import time
from types import NoneType
from typing import Annotated, Any, Concatenate, Self, get_type_hints

from fastapi import Depends, WebSocket as FastAPIWebSocket
from fastapi.params import Depends as Dependency
from starlette.requests import HTTPConnection
from starlette.types import Scope

from fastapi_canon.dependency_graph import (
    DependencyNode,
    call_node,
    dependencies_node,
)
from fastapi_canon.error import AnyError, ErrorDeclaration
from fastapi_canon.error.error import Error
from fastapi_canon.errors import (
    ConfigurationError,
    ErrorConfigurationError,
    FeatureConfigurationError,
)
from fastapi_canon.traversal import matched_route

from .alternatives import alternative
from .credentials import authentication_inputs, bound_check
from .declarations import keyword_decorator, normalize_raises
from .injection import gate_scope, injected_resolver_dependency
from .inputs import declared_queries, gate_arguments, input_validator
from .steps import (
    PUBLIC,
    AlternativeDependency,
    AuthenticationDependency,
    Check as _Check,
    GateResult,
    GateStep,
    ValueDependency,
    is_public,
    open_access,
    outputs,
)


@dataclass(frozen=True, slots=True)
class GateRequirements:
    dependencies: tuple[Dependency, ...]
    raises: tuple[AnyError, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class AdmissionDependency(Dependency):
    errors: tuple[AnyError, ...]
    operation_errors: tuple[AnyError, ...] = ()


@dataclass(frozen=True, slots=True)
class Gate:
    name: str
    _steps: tuple[GateStep, ...]

    def __post_init__(self) -> None:
        if not self._steps:
            raise ConfigurationError("Create a gate with authenticated() or @gate()")

    def __and__(self, other: Self) -> Self:
        _reject_public((*self._steps, *other._steps))
        steps = _distinct_steps((*self._steps, *other._steps))
        return type(self)(f"({self.name} & {other.name})", steps)

    def __or__(self, other: Self) -> Self:
        _reject_public((*self._steps, *other._steps))
        common = 0
        for left, right in zip(self._steps, other._steps, strict=False):
            if left is not right:
                break
            common += 1
        if common == len(self._steps):
            return self
        name = f"({self.name} | {other.name})"
        branches = (self._steps[common:], other._steps[common:])
        step = alternative(name, branches, gate_errors((*branches[0], *branches[1])))
        return type(self)(name, (*self._steps[:common], step))

    def returning(self, value: object) -> GateResult:
        _reject_public(self._steps)
        step = self._steps[-1]
        if isinstance(step.dependency, AlternativeDependency):
            raise ConfigurationError("Override an individual gate in an alternative")
        expected = bool if step.value_type is None else step.value_type
        if not isinstance(value, expected):
            raise ConfigurationError(
                f"Gate {self.name!r} must return an instance of {expected.__name__}"
            )
        return GateResult(self.name, step, value)


type Requirements = Gate | Sequence[Gate]


def authenticated(
    *,
    denied: AnyError,
    expires_at: Callable[[Any], float] | None = None,
    raises: Sequence[ErrorDeclaration] = (),
) -> Callable[[Callable[..., object]], Gate]:
    _validate_error(denied, status=401)
    declared = tuple(
        dict.fromkeys((denied, *normalize_raises(raises, parameter="raises")))
    )
    if expires_at is not None and (
        not callable(expires_at) or inspect.iscoroutinefunction(expires_at)
    ):
        raise ConfigurationError("expires_at= expects a synchronous callable")

    def deadline(value: object) -> float:
        assert expires_at is not None
        timestamp = expires_at(value)
        if (
            isinstance(timestamp, bool)
            or not isinstance(timestamp, (float, int))
            or not isfinite(timestamp)
        ):
            raise ConfigurationError("expires_at= must return a finite Unix timestamp")
        if timestamp <= time():
            raise denied.error()
        return timestamp

    expiry = None if expires_at is None else deadline

    def decorate(authenticate: Callable[..., object]) -> Gate:
        if (
            not inspect.isfunction(authenticate)
            or inspect.isgeneratorfunction(authenticate)
            or inspect.isasyncgenfunction(authenticate)
        ):
            raise ConfigurationError("@authenticated requires a sync or async function")
        identity = _concrete_class(_return_type(authenticate))
        if identity is None:
            raise ConfigurationError(
                f"@authenticated function {authenticate.__name__!r} must return a "
                "concrete identity class"
            )

        authenticate, credential = authentication_inputs(authenticate, denied)
        dependency = AuthenticationDependency(
            credential=credential,
            dependency=_supplier(identity, authenticate, expires_at=expiry),
            value_type=identity,
            source=authenticate,
            expires_at=expiry,
        )
        step = GateStep(dependency, authenticate, raises=declared)
        return Gate(authenticate.__name__, (step,))

    return decorate


@keyword_decorator("gate", method=False)
def gate(
    *,
    requires: Requirements = (),
    denied: AnyError | None = None,
    raises: Sequence[ErrorDeclaration] = (),
) -> Callable[[_Check], Gate]:
    prerequisites = gate_steps(requires)
    _reject_public(prerequisites)
    declared = normalize_raises(raises, parameter="raises")
    error = _FORBIDDEN if denied is None else denied
    _validate_error(error, status=403)

    def decorate(function: _Check) -> Gate:
        if (
            not callable(function)
            or inspect.isgeneratorfunction(function)
            or inspect.isasyncgenfunction(function)
        ):
            raise ConfigurationError("A gate requires a sync or async function")
        name = _name(function)
        result = _return_type(function)
        value_type = _concrete_class(result)
        if result is bool:
            enforce = Depends(_enforcer(function, error))
            step = GateStep(enforce, function, error, raises=declared)
        elif value_type is None:
            raise ConfigurationError(
                f"Gate {name!r} must be annotated to return bool or a concrete class"
            )
        elif denied is not None:
            raise ConfigurationError(
                f"Gate {name!r} returns {value_type.__name__}, so denied= has no "
                "effect. Raise an exception declared in raises= to deny access."
            )
        else:
            dependency = ValueDependency(
                dependency=_supplier(value_type, function),
                value_type=value_type,
                source=function,
            )
            step = GateStep(dependency, function, raises=declared)
        return Gate(name, _distinct_steps((*prerequisites, step)))

    return decorate


@dataclass(frozen=True, slots=True)
class PermissionDecorator:
    requires: Requirements
    denied: AnyError | None
    raises: tuple[ErrorDeclaration, ...]

    def __call__[T, **P](
        self, predicate: Callable[Concatenate[T, P], object]
    ) -> Callable[[T], Gate]:
        hints = get_type_hints(predicate, include_extras=True)
        first = next(iter(inspect.signature(predicate).parameters.values()), None)
        if (
            first is None
            or first.kind
            not in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
            or first.name not in hints
        ):
            raise ConfigurationError("@permission needs a typed first action parameter")
        if hints.get("return") is not bool:
            raise ConfigurationError("@permission must return bool")
        action_type = hints.pop(first.name)
        if not isinstance(action_type, type) or action_type is Any:
            raise ConfigurationError("@permission requires a concrete action type")
        decorate = gate(requires=self.requires, denied=self.denied, raises=self.raises)
        bound: dict[T, Gate] = {}

        def bind(action: T) -> Gate:
            if not isinstance(action, action_type):
                raise ConfigurationError(f"Expected a {action_type.__name__} action")
            try:
                existing = bound.get(action)
            except TypeError as error:
                raise ConfigurationError(
                    "The permission action must be hashable"
                ) from error
            if existing is None:
                existing = decorate(bound_check(predicate, hints, action))
                bound[action] = existing
            return existing

        return bind


@keyword_decorator("permission", method=False)
def permission(
    *,
    requires: Requirements = (),
    denied: AnyError | None = None,
    raises: Sequence[ErrorDeclaration] = (),
) -> PermissionDecorator:
    return PermissionDecorator(requires, denied, tuple(raises))


def admission_requirements(
    requires: Requirements,
    *,
    path: str,
    inherited: Sequence[AnyError],
    raises: Sequence[ErrorDeclaration] = (),
) -> GateRequirements:
    gates = gate_requirements(requires, path=path)
    local = normalize_raises(raises, parameter="raises")
    admission = admission_dependency(
        tuple(dict.fromkeys((*inherited, *gates.raises, *local)))
    )
    return GateRequirements(
        dependencies=(admission, *gates.dependencies),
        raises=admission.errors,
    )


def gate_requirements(requires: Requirements, *, path: str) -> GateRequirements:
    steps = gate_steps(requires)
    if not steps:
        return _EMPTY_REQUIREMENTS
    for step in steps:
        _validate_inputs(step.check, path)
    dependencies = tuple(step.dependency for step in steps)
    return GateRequirements(dependencies=dependencies, raises=gate_errors(steps))


def handshake_declares(scope: Scope, error: AnyError) -> bool:
    return any(
        isinstance(dep, AdmissionDependency) and error in dep.errors
        for dep in getattr(matched_route(scope), "dependencies", ())
    )


def admission_dependency(
    errors: tuple[AnyError, ...], *, operation_errors: tuple[AnyError, ...] = ()
) -> AdmissionDependency:
    return AdmissionDependency(
        _admit_connection, errors=errors, operation_errors=operation_errors
    )


async def _admit_connection(connection: HTTPConnection) -> AsyncGenerator[None]:
    admit_socket = getattr(
        connection.scope.get("endpoint"), "__canon_admission__", None
    )
    if not isinstance(connection, FastAPIWebSocket) or admit_socket is None:
        yield
        return
    async with admit_socket(connection):
        yield


def access_steps(
    steps: Iterable[GateStep],
    default: Sequence[GateStep] = (),
    *,
    operation: str,
) -> tuple[GateStep, ...]:
    declared = tuple(dict.fromkeys(steps))
    if PUBLIC not in declared:
        return declared or tuple(default)
    if len(declared) > 1:
        raise ConfigurationError(
            f"{operation} combines requires=public with a gate. "
            "requires= on a router applies to every operation below it."
        )
    return ()


def declares_access(dependencies: Iterable[object]) -> bool:
    declared = tuple(dependencies)
    return is_public(declared) or bool(gate_names(declared))


def reject_mixed_access(dependencies: Iterable[object], *, operation: str) -> None:
    declared = tuple(dependencies)
    if is_public(declared) and gate_names(declared):
        raise FeatureConfigurationError(
            f"{operation} combines requires=public with a gate. "
            "requires= on a router applies to every operation below it."
        )


def enforced(dependencies: Iterable[Dependency]) -> tuple[Dependency, ...]:
    return tuple(item for item in dependencies if item is not PUBLIC.dependency)


def is_public_marker(call: object) -> bool:
    return call is open_access


def gate_steps(requires: Requirements) -> tuple[GateStep, ...]:
    if isinstance(requires, Gate):
        return requires._steps
    raw: object = requires
    if (
        isinstance(raw, str)
        or not isinstance(raw, Sequence)
        or not all(isinstance(item, Gate) for item in requires)
    ):
        raise ConfigurationError("requires expects a Gate or a sequence of gates")
    listed: dict[GateStep, Gate] = {}
    for item in requires:
        own = item._steps[-1]
        earlier = listed.get(own)
        if earlier is not None and earlier._steps[-1] is not own:
            raise ConfigurationError(
                f"Gate {item.name!r} already runs before {earlier.name!r}. "
                f"List it before {earlier.name!r} or remove it."
            )
        for step in item._steps:
            listed.setdefault(step, item)
    if len(listed) > 1:
        _reject_public(listed)
    return _distinct_steps(tuple(listed))


def unbound_inputs(check: Callable[..., object], path: str) -> tuple[str, ...]:
    predicate = call_node(check, path=path)
    declared = declared_queries(check)
    return (
        *(name for name in predicate.query_names if name not in declared),
        *predicate.body_names,
    )


def operation_inputs(
    handler: _Check, steps: Sequence[GateStep], *, operation: str
) -> tuple[inspect.Parameter, ...]:
    if not steps:
        return ()
    checks = (
        step.check
        for step in steps
        if not isinstance(step.dependency, AuthenticationDependency)
    )
    return gate_arguments(handler, checks, operation=operation)


def gate_errors(steps: Sequence[GateStep]) -> tuple[AnyError, ...]:
    errors: dict[AnyError, None] = {}
    for step in steps:
        denied = () if step.denied is None else (step.denied,)
        errors.update(dict.fromkeys((*denied, *step.raises)))
    return tuple(errors)


def supplied_types(
    dependencies: Iterable[object], *, operation: str
) -> frozenset[type]:
    sources: dict[type, _Check] = {}
    for dependency in dependencies:
        if not isinstance(dependency, (ValueDependency, AlternativeDependency)):
            continue
        for value_type in outputs(dependency):
            source = sources.setdefault(value_type, dependency.source)
            if source is not dependency.source:
                raise FeatureConfigurationError(
                    f"Gates {_name(source)!r} and {_name(dependency.source)!r} both "
                    f"supply {value_type.__name__} to {operation}. "
                    "Keep one gate or return separate classes."
                )
    return frozenset(sources)


def admission_services(
    dependencies: Iterable[Dependency], *, path: str
) -> tuple[Any, ...]:
    return injected_services(dependencies_node(dependencies, path=path))


def injected_services(root: DependencyNode) -> tuple[Any, ...]:
    services = (injected_resolver_dependency(node.call) for node in root.walk())
    return tuple(dict.fromkeys(item for item in services if item is not None))


def gate_names(dependencies: Iterable[object]) -> tuple[str, ...]:
    names: dict[int, str] = {}
    for dependency in dependencies:
        if isinstance(dependency, (ValueDependency, AlternativeDependency)):
            names[id(dependency)] = _name(dependency.source)
            continue
        check = getattr(dependency, "dependency", None)
        name = getattr(check, _GATE_NAME, None)
        if isinstance(name, str):
            names[id(dependency)] = name
    return tuple(names.values())


class _ForbiddenError(Exception):
    pass


_GATE_NAME = "__canon_gate__"
_EMPTY_REQUIREMENTS = GateRequirements((), ())
_FORBIDDEN = Error(error=_ForbiddenError, status=403, code="forbidden")
public = Gate("public", (PUBLIC,))


def _reject_public(steps: Iterable[GateStep]) -> None:
    if PUBLIC in tuple(steps):
        raise ConfigurationError(
            "public marks an operation without a gate and cannot be combined, "
            "required by another gate or overridden"
        )


def _distinct_steps(steps: Sequence[GateStep]) -> tuple[GateStep, ...]:
    dependencies = [step.dependency for step in steps]
    supplied_types(dependencies, operation="the same operation")
    return tuple(dict.fromkeys(steps))


def _enforcer(check: _Check, denied: AnyError) -> Callable[..., Awaitable[None]]:
    async def enforce(
        _valid: Annotated[None, Depends(input_validator(check))],
        result: Annotated[object, Depends(check)],
    ) -> None:
        if result is not True:
            raise denied.error()

    enforce.__name__ = enforce.__qualname__ = f"gate_{_name(check)}"
    enforce.__dict__[_GATE_NAME] = _name(check)
    return enforce


def _supplier(
    value_type: type,
    source: _Check,
    *,
    expires_at: Callable[[Any], float] | None = None,
) -> Callable[..., Awaitable[None]]:
    async def supply(
        connection: HTTPConnection,
        _valid: Annotated[None, Depends(input_validator(source))],
        value: Annotated[object, Depends(source)],
    ) -> None:
        gate_scope(connection).bind(value_type, source, value, expires_at=expires_at)

    supply.__name__ = supply.__qualname__ = _name(source)
    return supply


def _return_type(function: _Check) -> object:
    target: Any = function
    while isinstance(target, partial):
        target = target.func
    if not inspect.isroutine(target):
        target = type(target).__call__
    return get_type_hints(target).get("return")


def _concrete_class(annotation: object) -> type | None:
    if (
        not isinstance(annotation, type)
        or annotation in (Any, object, NoneType, bool)
        or getattr(annotation, "_is_protocol", False)
    ):
        return None
    return annotation


def _validate_inputs(check: Callable[..., object], path: str) -> None:
    unbound = unbound_inputs(check, path)
    if unbound:
        raise ConfigurationError(
            f"Gate {_name(check)!r} on {path!r} cannot bind {unbound[0]!r}. "
            "Use a matching path parameter, Query(), Header(), Cookie() or an "
            "explicit dependency."
        )


def _name(function: _Check) -> str:
    return str(getattr(function, "__name__", type(function).__name__))


def _validate_error(error: AnyError, *, status: int) -> None:
    if not isinstance(error, Error) or error.status != status:
        raise ErrorConfigurationError(f"denied= expects an Error with status {status}")
    try:
        constructor = inspect.signature(error.error)
    except ValueError:
        return
    try:
        constructor.bind()
    except TypeError as exc:
        raise ErrorConfigurationError(
            f"denied= must be able to construct {error.error.__qualname__} "
            "without arguments. Use defaults or raise the exception in the gate."
        ) from exc
