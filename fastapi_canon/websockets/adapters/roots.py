from collections.abc import Callable
from typing import Any

from fastapi.params import Depends
from pydantic import BaseModel

from fastapi_canon.integration import attach_route
from fastapi_canon.routing import Access, AccessDeclaration
from fastapi_canon.websockets.connection import Connection
from fastapi_canon.websockets.endpoints import (
    AnyEndpoint,
    MethodEndpoint,
    SocketEndpoint,
    StreamEndpoint,
    route_name,
)
from fastapi_canon.websockets.protocol import (
    MethodDefinition,
    SubscriptionDefinition,
)
from fastapi_canon.websockets.routes import RegisteredRoute, StreamDependencies
from fastapi_canon.websockets.sockets import Socket
from fastapi_canon.websockets.streams import BinaryInput, BinaryOutput

type _Roots = tuple[tuple[str, tuple[type[Any], ...]], ...]
type _Operation = MethodDefinition | SubscriptionDefinition


def attach_dependency_roots(
    handler: Callable[..., Any],
    endpoint: AnyEndpoint,
    *,
    access: Access,
    calls: tuple[AccessDeclaration, ...],
) -> None:
    operation_errors = (
        {op.name: op.raises for op in _operations(endpoint)}
        if isinstance(endpoint, MethodEndpoint)
        else {route_name(endpoint): endpoint.raises}
    )
    source: Callable[..., object]
    match endpoint:
        case SocketEndpoint(socket=socket):
            source = socket.function
        case StreamEndpoint(stream=stream):
            source = stream.function
        case MethodEndpoint():
            source = calls[0].source if calls else handler
    route = RegisteredRoute(
        lambda: _dependency_roots(endpoint),
        _operation_gates(endpoint) if isinstance(endpoint, MethodEndpoint) else {},
        streams=lambda: _stream_dependencies(endpoint),
        operation_errors=operation_errors,
        handshake=AccessDeclaration(route_name(endpoint), source, access),
        calls=calls,
    )
    attach_route(handler, route)


def _dependency_roots(endpoint: AnyEndpoint) -> _Roots:
    match endpoint:
        case SocketEndpoint(socket=handler):
            supplied = _connection_types(handler.path_model) | {Socket}
        case StreamEndpoint(stream=handler):
            supplied = _connection_types(handler.path_model) | {
                BinaryInput,
                BinaryOutput,
            }
        case MethodEndpoint():
            return _method_roots(endpoint)
    injected = (item.dependency for item in handler.injected_parameters)
    roots = tuple(dict.fromkeys(item for item in injected if item not in supplied))
    return ((handler.name, roots),)


def _method_roots(endpoint: MethodEndpoint) -> _Roots:
    available = _connection_types(endpoint.path_model)
    return tuple(
        (operation.name, _operation_roots(operation, available))
        for operation in _operations(endpoint)
    )


def _connection_types(path_model: type[BaseModel] | None) -> frozenset[type[Any]]:
    supplied: tuple[type[Any], ...] = (Connection,)
    return frozenset(supplied if path_model is None else (*supplied, path_model))


def _stream_dependencies(endpoint: AnyEndpoint) -> StreamDependencies:
    if not isinstance(endpoint, MethodEndpoint):
        return ()
    return tuple(
        (
            stream.name,
            tuple(parameter.dependency for parameter in stream.injected_parameters),
        )
        for stream in endpoint.protocol.subscriptions
    )


def _operation_gates(endpoint: MethodEndpoint) -> dict[str, tuple[Depends, ...]]:
    return {
        operation.name: tuple(gate.step.dependency for gate in operation.gates)
        for operation in _operations(endpoint)
        if operation.gates
    }


def _operations(endpoint: MethodEndpoint) -> tuple[_Operation, ...]:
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
