import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, get_args, get_origin, get_type_hints

from fastapi.params import Cookie, Depends, Header, Query
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection

from fastapi_canon.routing import (
    AlternativeDependency,
    AuthenticationDependency,
    GateResult,
    GateScope,
    GateStep,
    GateValues,
    choose,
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
from .path_params import is_path_parameter


@dataclass(frozen=True, slots=True)
class CallGate:
    step: GateStep
    inputs: tuple[str, ...]
    injected: tuple[InjectedParameter, ...]

    @property
    def dependencies(self) -> tuple[type, ...]:
        if isinstance(self.step.dependency, AlternativeDependency):
            return self.step.dependency.services
        return tuple(item.dependency for item in self.injected)


def call_gates(
    steps: tuple[GateStep, ...],
    handler: Callable[..., Any],
    *,
    operation: str,
    added: tuple[inspect.Parameter, ...] = (),
    connection_variables: tuple[str, ...] = (),
) -> tuple[CallGate, ...]:
    if not steps:
        return ()
    hints = get_type_hints(handler, include_extras=True)
    hints.pop("return", None)
    hints.update((param.name, param.annotation) for param in added)
    gates = []
    for step in steps:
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
            elif isinstance(step.dependency, AuthenticationDependency):
                credential = step.dependency.credential
                if credential is not None and name == credential.name:
                    continue
                if annotation is not HTTPConnection:
                    raise ProtocolDefinitionError(
                        f"Authentication for {operation!r} cannot bind {name!r}. "
                        "Use HTTPConnection or Inject[T]."
                    )
                inputs.append(name)
            else:
                _check_argument(
                    parameter,
                    annotation,
                    hints,
                    operation=operation,
                    connection_variables=connection_variables,
                )
                inputs.append(name)
        gates.append(CallGate(step, tuple(inputs), tuple(injected)))
    return tuple(gates)


def _check_argument(
    parameter: inspect.Parameter,
    annotation: object,
    hints: Mapping[str, Any],
    *,
    operation: str,
    connection_variables: tuple[str, ...],
) -> None:
    name = parameter.name
    if not _binds_argument(parameter, annotation, hints):
        raise ProtocolDefinitionError(
            f"Gate for {operation!r} cannot bind {name!r}. "
            "Use Inject[T] or a matching typed operation argument."
        )
    if name in connection_variables and not is_path_parameter(hints[name]):
        raise ProtocolDefinitionError(
            f"Gate for {operation!r} reads connection path {name!r}. "
            "Mark the handler parameter with Path() or remove it."
        )


def _binds_argument(
    parameter: inspect.Parameter, annotation: object, hints: Mapping[str, Any]
) -> bool:
    name = parameter.name
    if name not in hints or injected_parameter(name, hints[name]) is not None:
        return False
    if isinstance(parameter.default, Depends) or any(
        isinstance(item, (Depends, Header, Cookie, Query))
        for item in get_args(annotation)
    ):
        return False
    return bool(_base_type(annotation) == _base_type(hints[name]))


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
        if isinstance(step.dependency, AlternativeDependency):
            await _choose(step.dependency, arguments, resolver, supplied=supplied)
            continue
        replaced = _replaced(step.check, _gate_scope(resolver))
        inputs = {name: arguments[name] for name in gate.inputs}
        for item in () if replaced else gate.injected:
            dependency = item.dependency
            if dependency in supplied:
                inputs[item.name] = supplied.get(dependency)
                continue
            if dependency not in services:
                services[dependency] = await resolver.resolve(dependency)
            inputs[item.name] = services[dependency]
        result = replaced() if replaced else await _call(step.check, inputs)
        if step.value_type is not None:
            supplied.bind(step.value_type, step.check, result)
            supply_values(resolver, supplied)
        elif result is not True:
            assert step.denied is not None
            raise step.denied.error()
    return supplied


async def _choose(
    choice: AlternativeDependency,
    arguments: Mapping[str, object],
    resolver: DependencyResolver,
    *,
    supplied: GateValues,
) -> None:
    scope = _gate_scope(resolver)
    context = resolver.values if isinstance(resolver, ContextResolver) else {}
    await choose(
        choice,
        arguments,
        supplied,
        scope=scope,
        resolve=resolver.resolve,
        contextual=context,
    )
    supply_values(resolver, supplied)
    if scope is not None and scope.expires_at is not None:
        connection = await resolver.resolve(Connection)
        apply_identity_expiry(scope, connection)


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
    scope = _gate_scope(resolver)
    if scope is None:
        value: object = await resolver.resolve(auth.value_type)
        return value
    async with scope.lock:
        if scope.bound(auth.value_type, auth.source):
            return scope.get(auth.value_type)
        replaced = _replaced(auth.source, scope)
        inputs: dict[str, Any] = dict.fromkeys(gate.inputs, scope.connection)
        if not replaced and auth.credential is not None:
            inputs[auth.credential.name] = await auth.credential(scope.connection)
        for item in () if replaced else gate.injected:
            inputs[item.name] = await resolver.resolve(item.dependency)
        value = replaced() if replaced else await _call(auth.source, inputs)
        connection = (
            await resolver.resolve(Connection) if auth.expires_at is not None else None
        )
        scope.bind(auth.value_type, auth.source, value, expires_at=auth.expires_at)
        if connection is not None:
            apply_identity_expiry(scope, connection)
        return scope.get(auth.value_type)


def _gate_scope(resolver: DependencyResolver) -> GateScope | None:
    if not isinstance(resolver, ContextResolver):
        return None
    scope = resolver.values.get(GateScope)
    return scope if isinstance(scope, GateScope) else None


def _replaced(
    check: Callable[..., object], scope: GateScope | None
) -> GateResult | None:
    app = None if scope is None else scope.connection.scope.get("app")
    result = getattr(app, "dependency_overrides", {}).get(check)
    return result if isinstance(result, GateResult) else None


async def _call(function: Callable[..., Any], inputs: dict[str, Any]) -> object:
    if inspect.iscoroutinefunction(function):
        result: object = await function(**inputs)
        return result
    return await run_in_threadpool(function, **inputs)


def _base_type(annotation: Any) -> Any:
    return (
        get_args(annotation)[0] if get_origin(annotation) is Annotated else annotation
    )
