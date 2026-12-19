import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, get_args, get_origin, get_type_hints

from fastapi.params import Depends
from starlette.concurrency import run_in_threadpool

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integrations.websockets.dependencies import (
    ContextResolver,
    RpcInjectedParameter,
    RpcResolver,
    injected_parameter,
)
from fastapi_canon.integrations.websockets.errors import ProtocolDefinitionError
from fastapi_canon.routing.gates import GateStep


@dataclass(frozen=True, slots=True)
class RpcGate:
    step: GateStep
    inputs: tuple[str, ...]
    injected: tuple[RpcInjectedParameter, ...]

    @property
    def dependencies(self) -> tuple[type, ...]:
        if self.step.identity is not None:
            return (self.step.identity,)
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
        predicate = step.predicate
        if predicate is None:
            gates.append(RpcGate(step, (), ()))
            continue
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
        for dependency in gate.dependencies:
            if dependency not in values:
                values[dependency] = await resolver.resolve(dependency)
        identity = gate.step.identity
        if identity is not None and not isinstance(values[identity], identity):
            raise ConfigurationError(
                "Authentication provider returned an invalid identity"
            )
        check = gate.step.predicate
        if check is None:
            continue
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


def _base_type(annotation: Any) -> Any:
    return (
        get_args(annotation)[0] if get_origin(annotation) is Annotated else annotation
    )
