import inspect
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from math import isfinite
from time import time
from typing import Annotated, Any, get_type_hints, overload

from fastapi import Depends
from fastapi import WebSocket as FastAPIWebSocket
from fastapi.dependencies.utils import get_dependant
from fastapi.params import Depends as Dependency
from starlette.requests import HTTPConnection
from starlette.routing import compile_path

from fastapi_canon.error import AnyError, Error, ErrorConfigurationError
from fastapi_canon.errors import ConfigurationError

from .declarations import normalize_raises
from .injection import identity_scope

type _Predicate = Callable[..., bool | Awaitable[bool]]


@dataclass(frozen=True, slots=True, kw_only=True)
class AuthenticationDependency(Dependency):
    identity: type
    authenticate: Callable[..., object]
    expires_at: Callable[[Any], float] | None


@dataclass(frozen=True, slots=True)
class GateRequirements:
    dependencies: tuple[Dependency, ...]
    raises: tuple[AnyError, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class AdmissionDependency(Dependency):
    errors: tuple[AnyError, ...]


@dataclass(frozen=True, slots=True, eq=False)
class GateStep:
    dependency: Dependency
    error: AnyError
    predicate: _Predicate | None = None
    raises: tuple[AnyError, ...] = ()

    @property
    def identity(self) -> type | None:
        if isinstance(self.dependency, AuthenticationDependency):
            return self.dependency.identity
        return None


@dataclass(frozen=True, slots=True)
class Gate:
    name: str
    _steps: tuple[GateStep, ...]

    def __post_init__(self) -> None:
        if not self._steps:
            raise ConfigurationError("Create a gate with authenticated() or @gate")


type Requirements = Gate | Sequence[Gate]


def authenticated(
    *, error: AnyError, expires_at: Callable[[Any], float] | None = None
) -> Callable[[Callable[..., object]], Gate]:
    _validate_error(error, status=401)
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
            raise error.exception()
        return timestamp

    expiry = None if expires_at is None else deadline

    def decorate(authenticate: Callable[..., object]) -> Gate:
        if (
            not inspect.isfunction(authenticate)
            or inspect.isgeneratorfunction(authenticate)
            or inspect.isasyncgenfunction(authenticate)
        ):
            raise ConfigurationError("@authenticated requires a sync or async function")
        identity = get_type_hints(authenticate).get("return")
        if not isinstance(identity, type) or identity in (
            Any,
            object,
            type(None),
            bool,
        ):
            raise ConfigurationError(
                f"@authenticated function {authenticate.__name__!r} must return a concrete identity class"
            )

        async def require_identity(
            connection: HTTPConnection,
            value: Annotated[object, Depends(authenticate)],
        ) -> None:
            identity_scope(connection).bind(
                identity, authenticate, value, expires_at=expiry
            )

        name = authenticate.__name__
        require_identity.__name__ = require_identity.__qualname__ = name
        dependency = AuthenticationDependency(
            dependency=require_identity,
            identity=identity,
            authenticate=authenticate,
            expires_at=expiry,
        )
        return Gate(name, (GateStep(dependency, error),))

    return decorate


@overload
def gate(
    predicate: _Predicate,
    /,
    *,
    requires: Requirements = (),
    denied: AnyError | None = None,
    raises: Sequence[AnyError] = (),
) -> Gate: ...


@overload
def gate(
    *,
    requires: Requirements = (),
    denied: AnyError | None = None,
    raises: Sequence[AnyError] = (),
) -> Callable[[_Predicate], Gate]: ...


def gate(
    predicate: _Predicate | None = None,
    /,
    *,
    requires: Requirements = (),
    denied: AnyError | None = None,
    raises: Sequence[AnyError] = (),
) -> Gate | Callable[[_Predicate], Gate]:
    prerequisites = gate_steps(requires)
    declared = normalize_raises(raises, parameter="raises")
    error = _FORBIDDEN if denied is None else denied
    _validate_error(error, status=403)

    def decorate(check: _Predicate) -> Gate:
        if (
            not callable(check)
            or inspect.isgeneratorfunction(check)
            or inspect.isasyncgenfunction(check)
        ):
            raise ConfigurationError("A gate requires a sync or async predicate")

        async def enforce(result: Annotated[object, Depends(check)]) -> None:
            if result is not True:
                raise error.exception()

        name = getattr(check, "__name__", type(check).__name__)
        enforce.__name__ = enforce.__qualname__ = f"gate_{name}"
        step = GateStep(Depends(enforce), error, check, raises=declared)
        return Gate(name, (*prerequisites, step))

    return decorate if predicate is None else decorate(predicate)


def admission_requirements(
    requires: Requirements,
    *,
    path: str,
    inherited: Sequence[AnyError],
    raises: Sequence[AnyError] = (),
) -> GateRequirements:
    gates = gate_requirements(requires, path=path)
    local = normalize_raises(raises, parameter="raises")
    errors = (*inherited, *gates.raises, *local)
    if not errors:
        return gates
    admission = admission_dependency(errors, prepare_gates=bool(gates.dependencies))
    return GateRequirements(
        dependencies=(admission, *gates.dependencies),
        raises=tuple(dict.fromkeys(errors)),
    )


def gate_requirements(requires: Requirements, *, path: str) -> GateRequirements:
    steps = gate_steps(requires)
    if not steps:
        return _EMPTY_REQUIREMENTS
    for step in steps:
        if isinstance(step.dependency, AuthenticationDependency):
            _validate_inputs(step.dependency.authenticate, path)
        elif step.predicate is not None:
            _validate_inputs(step.predicate, path)
    dependencies = tuple(step.dependency for step in steps)
    return GateRequirements(dependencies=dependencies, raises=gate_errors(steps))


def admission_dependency(
    errors: Sequence[AnyError], *, prepare_gates: bool = True
) -> AdmissionDependency:
    async def prepare(connection: HTTPConnection) -> AsyncGenerator[None]:
        if not prepare_gates or not isinstance(connection, FastAPIWebSocket):
            yield
            return
        admit = connection.scope["endpoint"].__canon_admission__
        async with admit(connection, errors):
            yield

    return AdmissionDependency(prepare, errors=tuple(errors))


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
    steps: dict[GateStep, None] = {}
    for item in requires:
        steps.update(dict.fromkeys(item._steps))
    return tuple(steps)


def gate_errors(steps: Sequence[GateStep]) -> tuple[AnyError, ...]:
    errors: dict[AnyError, None] = {}
    for step in steps:
        errors.update(dict.fromkeys((step.error, *step.raises)))
    return tuple(errors)


class _ForbiddenError(Exception):
    pass


_EMPTY_REQUIREMENTS = GateRequirements((), ())
_FORBIDDEN = Error(error=_ForbiddenError, status=403, code="forbidden")


def _validate_error(error: AnyError, *, status: int) -> None:
    if not isinstance(error, Error) or error.status != status:
        raise ErrorConfigurationError(f"Expected an Error with status {status}")


def _validate_inputs(check: Callable[..., object], path: str) -> None:
    _, path_format, _ = compile_path(path)
    predicate = get_dependant(path=path_format, call=check)
    fields = [
        *predicate.query_params,
        *predicate.body_params,
        *predicate.header_params,
        *predicate.cookie_params,
    ]
    if fields:
        name = getattr(check, "__name__", type(check).__name__)
        raise ConfigurationError(
            f"Gate {name!r} on {path!r} cannot bind {fields[0].name!r}. "
            "Use a matching path parameter or an explicit dependency."
        )
