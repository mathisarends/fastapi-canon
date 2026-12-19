import inspect
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Self, overload

from fastapi import Depends
from fastapi.dependencies.utils import get_dependant
from fastapi.params import Depends as Dependency
from starlette.routing import compile_path

from fastapi_canon.error import AnyError, Error, ErrorConfigurationError
from fastapi_canon.error.openapi import PermissionDependency
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing.injection import injected_resolver
from fastapi_canon.routing.policy import RouterPolicy

type _Predicate = Callable[..., bool | Awaitable[bool]]


@dataclass(frozen=True, slots=True, eq=False)
class _Step:
    dependency: Dependency
    error: AnyError
    predicate: _Predicate | None = None


@dataclass(frozen=True, slots=True)
class Gate:
    name: str
    _steps: tuple[_Step, ...]
    _permissions: Dependency | None = None

    def __post_init__(self) -> None:
        if not self._steps:
            raise ConfigurationError("Create a gate with authenticated() or @gate")

    def permission(self, required: str) -> Self:
        if self._permissions is None:
            raise ConfigurationError(
                "Use authenticated(..., permissions=...) before .permission()"
            )
        if not isinstance(required, str) or not required.strip():
            raise ConfigurationError("Expected a nonempty permission string")

        async def enforce(
            granted: Annotated[Collection[str], self._permissions],
        ) -> None:
            if required not in granted:
                raise _ForbiddenError

        name = f"{self.name}_permission_{required}"
        enforce.__name__ = enforce.__qualname__ = name
        dependency = PermissionDependency(dependency=enforce, permission=required)
        step = _Step(dependency, _FORBIDDEN)
        return type(self)(name, (*self._steps, step))


type Requirements = Gate | Sequence[Gate]


def authenticated[IdentityT](
    identity: type[IdentityT],
    *,
    error: AnyError,
    permissions: Callable[[IdentityT], Collection[str]] | None = None,
) -> Gate:
    if not isinstance(identity, type):
        raise ConfigurationError("authenticated requires an identity class")
    _validate_error(error, status=401)

    async def require_identity(
        value: Annotated[object, Depends(injected_resolver(identity))],
    ) -> IdentityT:
        if not isinstance(value, identity):
            raise ConfigurationError(
                "Authentication provider returned an invalid identity"
            )
        return value

    name = f"authenticated_{identity.__name__}"
    require_identity.__name__ = require_identity.__qualname__ = name
    identity_dependency = Depends(require_identity)
    steps = (_Step(identity_dependency, error),)
    if permissions is None:
        return Gate(name, steps)
    if not callable(permissions) or inspect.iscoroutinefunction(permissions):
        raise ConfigurationError("permissions requires a synchronous callable")

    async def read_permissions(
        account: Annotated[IdentityT, identity_dependency],
    ) -> Collection[str]:
        granted = permissions(account)
        if (
            isinstance(granted, str | bytes | Mapping)
            or not isinstance(granted, Collection)
            or not all(isinstance(item, str) for item in granted)
        ):
            raise ConfigurationError("permissions must return a collection of strings")
        return granted

    return Gate(name, steps, Depends(read_permissions))


@overload
def gate(
    predicate: _Predicate,
    /,
    *,
    requires: Requirements = (),
    denied: AnyError | None = None,
) -> Gate: ...


@overload
def gate(
    *, requires: Requirements = (), denied: AnyError | None = None
) -> Callable[[_Predicate], Gate]: ...


def gate(
    predicate: _Predicate | None = None,
    /,
    *,
    requires: Requirements = (),
    denied: AnyError | None = None,
) -> Gate | Callable[[_Predicate], Gate]:
    prerequisites = _steps(requires)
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
        step = _Step(Depends(enforce), error, check)
        return Gate(name, (*prerequisites, step))

    return decorate if predicate is None else decorate(predicate)


def gate_policy(requires: Requirements, *, path: str) -> RouterPolicy:
    steps = _steps(requires)
    if not steps:
        return _EMPTY_POLICY
    for step in steps:
        if step.predicate is not None:
            _validate_inputs(step.predicate, path)
    dependencies = [step.dependency for step in steps]
    errors = [step.error for step in steps]
    return RouterPolicy(dependencies=dependencies, raises=errors)


class _ForbiddenError(Exception):
    pass


_EMPTY_POLICY = RouterPolicy()
_FORBIDDEN = Error(_ForbiddenError, status=403, code="forbidden")


def _steps(requires: Requirements) -> tuple[_Step, ...]:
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
