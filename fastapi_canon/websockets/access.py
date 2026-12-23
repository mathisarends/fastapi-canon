import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, get_args, get_origin, get_type_hints

from fastapi.params import Depends
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection

from fastapi_canon.routing import (
    AuthenticationDependency,
    GateScope,
    GateStep,
    GateValues,
)

from .connection import Connection
from .dependencies import (
    ContextResolver,
    DependencyResolver,
    InjectedParameter,
    injected_parameter,
    supply_values,
)
from .errors import ProtocolDefinitionError


@dataclass(frozen=True, slots=True)
class CallGate:
    step: GateStep
    inputs: tuple[str, ...]
    injected: tuple[InjectedParameter, ...]

    @property
    def dependencies(self) -> tuple[type, ...]:
        return tuple(item.dependency for item in self.injected)


def call_gates(
    steps: tuple[GateStep, ...], handler: Callable[..., Any], *, operation: str
) -> tuple[CallGate, ...]:
    if not steps:
        return ()
    hints = get_type_hints(handler, include_extras=True)
    hints.pop("return", None)
    gates = []
    for step in steps:
        authenticates = isinstance(step.dependency, AuthenticationDependency)
        inputs = []
        injected = []
        annotations = get_type_hints(step.check, include_extras=True)
        for name, parameter in inspect.signature(step.check).parameters.items():
            annotation = annotations.get(name)
            dependency = injected_parameter(name, annotation)
            if parameter.kind not in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                raise ProtocolDefinitionError(
                    f"WebSocket gate parameter {name!r} must be named"
                )
            if dependency is not None:
                injected.append(dependency)
            elif authenticates:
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
        gates.append(CallGate(step, tuple(inputs), tuple(injected)))
    return tuple(gates)


async def authorize(
    gates: tuple[CallGate, ...],
    arguments: Mapping[str, object],
    resolver: DependencyResolver,
) -> GateValues:
    supplied = GateValues()
    services: dict[type, object] = {}
    for gate in gates:
        step = gate.step
        if isinstance(step.dependency, AuthenticationDependency):
            auth = step.dependency
            identity = await _authenticate(auth, gate, resolver)
            supplied.bind(auth.value_type, auth.source, identity)
            continue
        inputs = {name: arguments[name] for name in gate.inputs}
        for item in gate.injected:
            dependency = item.dependency
            if dependency in supplied:
                inputs[item.name] = supplied.get(dependency)
                continue
            if dependency not in services:
                services[dependency] = await resolver.resolve(dependency)
            inputs[item.name] = services[dependency]
        result = await _call(step.check, inputs)
        if step.value_type is not None:
            supplied.bind(step.value_type, step.check, result)
            supply_values(resolver, supplied)
        elif result is not True:
            assert step.denied is not None
            raise step.denied.exception()
    return supplied


def with_gate_values(
    resolver: DependencyResolver, supplied: GateValues
) -> DependencyResolver:
    supply_values(resolver, supplied)
    return ContextResolver(resolver, supplied.values())


def apply_value_expiry(
    values: Mapping[type[Any], object], connection: Connection
) -> None:
    gates = values.get(GateScope)
    if isinstance(gates, GateScope):
        apply_identity_expiry(gates, connection)


def apply_identity_expiry(scope: GateScope, connection: Connection) -> None:
    deadline = scope.expires_at
    if deadline is not None and (
        connection.expires_at is None or deadline < connection.expires_at
    ):
        connection.expire_at(deadline)


async def _authenticate(
    auth: AuthenticationDependency, gate: CallGate, resolver: DependencyResolver
) -> object:
    scope = (
        resolver.values.get(GateScope)
        if isinstance(resolver, ContextResolver)
        else None
    )
    if not isinstance(scope, GateScope):
        value: object = await resolver.resolve(auth.value_type)
        return value
    async with scope.lock:
        if not scope.bound(auth.value_type, auth.source):
            inputs: dict[str, Any] = dict.fromkeys(gate.inputs, scope.connection)
            for item in gate.injected:
                inputs[item.name] = await resolver.resolve(item.dependency)
            value = await _call(auth.source, inputs)
            connection = (
                await resolver.resolve(Connection)
                if auth.expires_at is not None
                else None
            )
            scope.bind(auth.value_type, auth.source, value, expires_at=auth.expires_at)
            if connection is not None:
                apply_identity_expiry(scope, connection)
        return scope.get(auth.value_type)


async def _call(function: Callable[..., Any], inputs: dict[str, Any]) -> object:
    if inspect.iscoroutinefunction(function):
        result: object = await function(**inputs)
        return result
    return await run_in_threadpool(function, **inputs)


def _base_type(annotation: Any) -> Any:
    return (
        get_args(annotation)[0] if get_origin(annotation) is Annotated else annotation
    )
