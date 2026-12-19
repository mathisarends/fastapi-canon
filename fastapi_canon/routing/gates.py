import inspect
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Annotated, overload

from fastapi import Depends
from fastapi.dependencies.utils import get_dependant
from fastapi.params import Depends as Dependency
from starlette.requests import HTTPConnection
from starlette.routing import compile_path

from fastapi_canon.error import AnyError, Error, ErrorConfigurationError
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing.injection import ADMISSION, Admission, injected_resolver
from fastapi_canon.routing.policy import RouterPolicy, normalize_raises

type _Predicate = Callable[..., bool | Awaitable[bool]]


@dataclass(frozen=True, slots=True, kw_only=True)
class AdmissionDependency(Dependency):
    errors: tuple[AnyError, ...]


@dataclass(frozen=True, slots=True, eq=False)
class GateStep:
    dependency: Dependency
    error: AnyError
    predicate: _Predicate | None = None
    identity: type | None = None
    raises: tuple[AnyError, ...] = ()


@dataclass(frozen=True, slots=True)
class Gate:
    name: str
    _steps: tuple[GateStep, ...]

    def __post_init__(self) -> None:
        if not self._steps:
            raise ConfigurationError("Create a gate with authenticated() or @gate")


type Requirements = Gate | Sequence[Gate]


def authenticated(identity: type, *, error: AnyError) -> Gate:
    if not isinstance(identity, type):
        raise ConfigurationError("authenticated requires an identity class")
    _validate_error(error, status=401)

    async def require_identity(
        connection: HTTPConnection,
        value: Annotated[object, Depends(injected_resolver(identity))],
    ) -> None:
        if not isinstance(value, identity):
            raise ConfigurationError(
                "Authentication provider returned an invalid identity"
            )

        admission: Admission | None = connection.scope.get(ADMISSION)
        if admission is not None:
            admission.identities[identity] = value

    name = f"authenticated_{identity.__name__}"
    require_identity.__name__ = require_identity.__qualname__ = name
    return Gate(name, (GateStep(Depends(require_identity), error, identity=identity),))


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


def gate_policy(requires: Requirements, *, path: str) -> RouterPolicy:
    steps = gate_steps(requires)
    if not steps:
        return _EMPTY_POLICY
    for step in steps:
        if step.predicate is not None:
            _validate_inputs(step.predicate, path)
    dependencies = [step.dependency for step in steps]
    return RouterPolicy(dependencies=dependencies, raises=gate_errors(steps))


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
    return tuple(dict.fromkeys(step for item in requires for step in item._steps))


def gate_errors(steps: Sequence[GateStep]) -> tuple[AnyError, ...]:
    errors = [error for step in steps for error in (step.error, *step.raises)]
    return tuple(dict.fromkeys(errors))


class _ForbiddenError(Exception):
    pass


_EMPTY_POLICY = RouterPolicy()
_FORBIDDEN = Error(_ForbiddenError, status=403, code="forbidden")


def _validate_error(error: AnyError, *, status: int) -> None:
    if not isinstance(error, Error) or error.status != status:
        raise ErrorConfigurationError(f"Expected an Error with status {status}")


def _validate_inputs(check: _Predicate, path: str) -> None:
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
