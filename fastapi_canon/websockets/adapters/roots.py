from collections.abc import Callable
from typing import Any

from fastapi.params import Depends

from fastapi_canon.integration import attach_route
from fastapi_canon.websockets.connection import Connection
from fastapi_canon.websockets.endpoints import RpcAnyEndpoint, RpcEndpoint
from fastapi_canon.websockets.protocol import (
    RpcMethodDefinition,
    RpcSubscriptionDefinition,
)
from fastapi_canon.websockets.routes import RegisteredRpcRoute

type _Roots = tuple[tuple[str, tuple[type[Any], ...] | None], ...]
type _Operation = RpcMethodDefinition | RpcSubscriptionDefinition


def attach_dependency_roots(
    handler: Callable[..., Any], endpoint: RpcAnyEndpoint
) -> None:
    route = RegisteredRpcRoute(
        lambda: _dependency_roots(endpoint),
        _operation_gates(endpoint) if isinstance(endpoint, RpcEndpoint) else {},
    )
    attach_route(handler, route)


def _dependency_roots(endpoint: RpcAnyEndpoint) -> _Roots:
    if not isinstance(endpoint, RpcEndpoint):
        return ((endpoint.name, None),)
    path_model = endpoint.path_model
    available: frozenset[type[Any]] = (
        frozenset({Connection})
        if path_model is None
        else frozenset({Connection, path_model})
    )
    return tuple(
        (operation.name, _operation_roots(operation, available))
        for operation in _operations(endpoint)
    )


def _operation_gates(endpoint: RpcEndpoint) -> dict[str, tuple[Depends, ...]]:
    return {
        operation.name: tuple(gate.step.dependency for gate in operation.gates)
        for operation in _operations(endpoint)
        if operation.gates
    }


def _operations(endpoint: RpcEndpoint) -> tuple[_Operation, ...]:
    protocol = endpoint.protocol
    return (*protocol.methods, *protocol.subscriptions)


def _operation_roots(
    operation: _Operation, available: frozenset[type[Any]]
) -> tuple[type[Any], ...]:
    required = [parameter.dependency for parameter in operation.injected_parameters]
    supplied = set(available)
    for gate in operation.gates:
        required.extend(gate.dependencies)
        if gate.step.value_type is not None:
            supplied.add(gate.step.value_type)
    return tuple(dict.fromkeys(item for item in required if item not in supplied))
