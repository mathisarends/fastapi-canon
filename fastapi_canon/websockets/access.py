import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, get_args, get_origin, get_type_hints

from fastapi.params import Depends
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing import (
    AuthenticationDependency,
    GateStep,
    IdentityScope,
)

from .connection import Connection
from .dependencies import (
    ContextResolver,
    RpcInjectedParameter,
    RpcResolver,
    injected_parameter,
)
from .errors import ProtocolDefinitionError


@dataclass(frozen=True, slots=True)
class RpcGate:
    step: GateStep
    inputs: tuple[str, ...]
    injected: tuple[RpcInjectedParameter, ...]

    @property
    def dependencies(self) -> tuple[type, ...]:
        return tuple(item.dependency for item in self.injected)


def rpc_gates(
    steps: tuple[GateStep, ...], handler: Callable[..., Any], *, operation: str
) -> tuple[RpcGate, ...]:
    if not steps:
        return ()
    hints = get_type_hints(handler, include_extras=True)
    hints.pop("return", None)
    gates = []
    for step in steps:
        auth = (
            step.dependency
            if isinstance(step.dependency, AuthenticationDependency)
            else None
        )
        predicate = auth.authenticate if auth is not None else step.predicate
        assert predicate is not None
        inputs = []
        injected = []
        annotations = get_type_hints(predicate, include_extras=True)
        for name, parameter in inspect.signature(predicate).parameters.items():
            annotation = annotations.get(name)
            dependency = injected_parameter(name, annotation)
            if parameter.kind not in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                raise ProtocolDefinitionError(
                    f"RPC gate parameter {name!r} must be named"
                )
            if dependency is not None:
                injected.append(dependency)
            elif auth is not None:
                if annotation is not HTTPConnection:
                    raise ProtocolDefinitionError(
                        f"Authentication for {operation!r} cannot bind {name!r}. "
                        "Use HTTPConnection or Inject[T]."
                    )
                inputs.append(name)
            elif (
                name not in hints
                or injected_parameter(name, hints[name]) is not None
                or isinstance(parameter.default, Depends)
                or any(isinstance(item, Depends) for item in get_args(annotation))
                or _base_type(annotation) != _base_type(hints[name])
            ):
                raise ProtocolDefinitionError(
                    f"Gate for {operation!r} cannot bind {name!r}. "
                    "Use Inject[T] or a matching typed operation argument."
                )
            else:
                inputs.append(name)
        gates.append(RpcGate(step, tuple(inputs), tuple(injected)))
    return tuple(gates)


async def authorize(
    gates: tuple[RpcGate, ...], arguments: Mapping[str, object], resolver: RpcResolver
) -> RpcResolver:
    values: dict[type, object] = {}
    for gate in gates:
        if isinstance(gate.step.dependency, AuthenticationDependency):
            auth = gate.step.dependency
            values[auth.identity] = await _authenticate(auth, gate, resolver)
            continue
        for dependency in gate.dependencies:
            if dependency not in values:
                values[dependency] = await resolver.resolve(dependency)
        check = gate.step.predicate
        assert check is not None
        inputs = {name: arguments[name] for name in gate.inputs}
        for item in gate.injected:
            inputs[item.name] = values[item.dependency]
        if inspect.iscoroutinefunction(check):
            result = await check(**inputs)
        else:
            result = await run_in_threadpool(check, **inputs)
        if result is not True:
            raise gate.step.error.exception()
    return ContextResolver(resolver, values)


def apply_value_expiry(
    values: Mapping[type[Any], object], connection: Connection
) -> None:
    identities = values.get(IdentityScope)
    if isinstance(identities, IdentityScope):
        apply_identity_expiry(identities, connection)


def apply_identity_expiry(scope: IdentityScope, connection: Connection) -> None:
    deadline = scope.expires_at
    if deadline is not None and (
        connection.expires_at is None or deadline < connection.expires_at
    ):
        connection.expire_at(deadline)


async def _authenticate(
    auth: AuthenticationDependency, gate: RpcGate, resolver: RpcResolver
) -> object:
    scope = (
        resolver.values.get(IdentityScope)
        if isinstance(resolver, ContextResolver)
        else None
    )
    if not isinstance(scope, IdentityScope):
        value: object = await resolver.resolve(auth.identity)
        if not isinstance(value, auth.identity):
            raise ConfigurationError("Invalid standalone RPC identity")
        return value
    async with scope.lock:
        if not scope.verified(auth.identity, auth.authenticate):
            inputs: dict[str, Any] = dict.fromkeys(gate.inputs, scope.connection)
            for item in gate.injected:
                inputs[item.name] = await resolver.resolve(item.dependency)
            if inspect.iscoroutinefunction(auth.authenticate):
                value = await auth.authenticate(**inputs)
            else:
                value = await run_in_threadpool(auth.authenticate, **inputs)
            connection = (
                await resolver.resolve(Connection)
                if auth.expires_at is not None
                else None
            )
            scope.bind(
                auth.identity, auth.authenticate, value, expires_at=auth.expires_at
            )
            if connection is not None:
                apply_identity_expiry(scope, connection)
        return scope.get(auth.identity)


def _base_type(annotation: Any) -> Any:
    return (
        get_args(annotation)[0] if get_origin(annotation) is Annotated else annotation
    )
