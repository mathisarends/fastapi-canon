from typing import Any

from fastapi_canon.websockets.connection import Connection
from fastapi_canon.websockets.dependencies import call_scope
from fastapi_canon.websockets.endpoints import RpcAnyEndpoint, RpcEndpoint
from fastapi_canon.websockets.namespace import WebSocketNamespace
from fastapi_canon.websockets.protocol import (
    RpcMethodDefinition,
    RpcSubscriptionDefinition,
)
from fastapi_canon.websockets.routes import RegisteredRpcRoute

from .handlers import RouterHandlers, rpc_identities

type _Roots = tuple[tuple[str, tuple[type[Any], ...] | None], ...]


def registered_route(
    endpoint: RpcAnyEndpoint, handlers: RouterHandlers, *, custom: bool
) -> RegisteredRpcRoute:
    return RegisteredRpcRoute(
        lambda: _dependency_roots(endpoint, handlers, custom=custom),
        rpc_identities(endpoint) if isinstance(endpoint, RpcEndpoint) else frozenset(),
    )


def _dependency_roots(
    endpoint: RpcAnyEndpoint, handlers: RouterHandlers, *, custom: bool
) -> _Roots:
    if not isinstance(endpoint, RpcEndpoint):
        return ((endpoint.name, None),)
    snapshot = WebSocketNamespace()
    for namespace in endpoint.namespaces:
        snapshot.include_namespace(namespace)
    protocol = snapshot.freeze()
    available = _available_types(endpoint, handlers)
    external = custom or _external(endpoint, handlers)
    operations: tuple[RpcMethodDefinition | RpcSubscriptionDefinition, ...] = (
        *protocol.methods,
        *protocol.subscriptions,
    )
    return tuple(
        (operation.name, _operation_roots(operation, available, external=external))
        for operation in operations
    )


def _available_types(
    endpoint: RpcEndpoint[Any], handlers: RouterHandlers
) -> frozenset[type[Any]]:
    context = handlers.context
    available: set[type[Any]] = {Connection, *context.values}
    if context.dependency is not None and endpoint.context is not None:
        available.add(endpoint.context)
    if endpoint.path_model is not None:
        available.add(endpoint.path_model)
    return frozenset(available)


def _external(endpoint: RpcEndpoint[Any], handlers: RouterHandlers) -> bool:
    return (
        handlers.resolution.external
        or handlers.defaults.before_accept is not None
        or endpoint.before_accept is not None
    )


def _operation_roots(
    operation: RpcMethodDefinition | RpcSubscriptionDefinition,
    available: frozenset[type[Any]],
    *,
    external: bool,
) -> tuple[type[Any], ...] | None:
    required = [parameter.dependency for parameter in operation.injected_parameters]
    supplied = set(available)
    for gate in operation.gates:
        required.extend(gate.dependencies)
        if gate.step.identity is not None:
            supplied.add(gate.step.identity)
    dependencies = tuple(
        dict.fromkeys(item for item in required if item not in supplied)
    )
    if dependencies and (
        external or operation.resolver_scope not in (None, call_scope)
    ):
        return None
    return dependencies
