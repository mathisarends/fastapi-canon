from collections.abc import Callable
from typing import Any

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
        _identities(endpoint) if isinstance(endpoint, RpcEndpoint) else frozenset(),
    )
    attach_route(handler, route)


def _dependency_roots(endpoint: RpcAnyEndpoint) -> _Roots:
    if not isinstance(endpoint, RpcEndpoint):
        return ((endpoint.name, None),)
    available = frozenset(
        item
        for item in (Connection, endpoint.context, endpoint.path_model)
        if item is not None
    )
    return tuple(
        (operation.name, _operation_roots(operation, available))
        for operation in _operations(endpoint)
    )


def _identities(endpoint: RpcEndpoint[Any]) -> frozenset[type]:
    found: set[type] = set()
    for operation in _operations(endpoint):
        found.update(
            gate.step.identity
            for gate in operation.gates
            if gate.step.identity is not None
        )
    return frozenset(found)


def _operations(endpoint: RpcEndpoint[Any]) -> tuple[_Operation, ...]:
    protocol = endpoint.protocol
    return (*protocol.methods, *protocol.subscriptions)


def _operation_roots(
    operation: _Operation, available: frozenset[type[Any]]
) -> tuple[type[Any], ...]:
    required = [parameter.dependency for parameter in operation.injected_parameters]
    supplied = set(available)
    for gate in operation.gates:
        required.extend(gate.dependencies)
        if gate.step.identity is not None:
            supplied.add(gate.step.identity)
    return tuple(dict.fromkeys(item for item in required if item not in supplied))
