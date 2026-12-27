from __future__ import annotations

import keyword
from itertools import chain

from fastapi_canon.codegen import (
    pascal_case,
    python_identifier as identifier,
    schema_name,
)
from fastapi_canon.websockets.codegen.ir import (
    BinaryStreamDecl,
    ClientIr,
    MessageStreamDecl,
    RouteDecl,
    SocketDecl,
    UnsupportedSchemaError,
    connect_variables,
    named_error_codes,
)
from fastapi_canon.websockets.codegen.names import (
    NameBinding,
    NamespaceViewNode,
    assert_unique_names,
    validate_namespace_names,
    walk_namespaces,
)

from .naming import api_class_name, constant, model_field_name

_CONNECT_OPTIONS = (
    "open_connections",
    "path_variables",
    "auth",
    "transports",
    "middleware",
    "retry_attempts",
    "retry_attempt_timeout_seconds",
    "cls",
    "headers",
    "lazy",
    "reconnect",
    "reconnect_initial_delay_seconds",
    "reconnect_max_delay_seconds",
    "stream_queue_size",
    "stream_overflow",
    "request_timeout_seconds",
    "connections",
    "socket_factory",
    "reconnect_max_attempts",
    "reconnect_should_retry",
    "reconnect_random",
    "on_state_change",
    "on_stream_overflow",
)


_PACKAGE_EXPORTS = (
    "WebSocketOptions",
    "WebSocketAdapter",
    "WebSocketStateHandler",
    "ClientTransport",
    "WebSocketClientMiddleware",
    "WebSocketClientCall",
    "WebSocketClientCallOutcome",
    "WebSocketError",
    "WebSocketConnectionState",
    "WebSocketStreamInfo",
    "WebSocketStreamOverflowHandler",
    "WebSocketConnectError",
    "WebSocketConnectionLostError",
    "WebSocketStreamValidationError",
    "WebSocketRemoteError",
    "WebSocketRequestTimeoutError",
    "WebSocketResponseValidationError",
    "WebSocketTransportError",
)


_STREAM_EXPORTS = (
    "BinaryChannel",
    "BinaryInputEnd",
    "BinaryInputTransport",
    "BinaryReceiver",
    "BinarySender",
    "BinaryStreamEndpoint",
    "BinaryStreamName",
    "BinaryStreamOpener",
    "BinaryStreamTransport",
    "BinaryStreamTimeoutError",
    "BinaryWebSocketStream",
    "WebSocketClosedError",
    "WebSocketFailedError",
    "WebSocketRefusedError",
    "WebSocketOpenerError",
)


SOCKET_EXPORTS = (
    "SocketMessage",
    "SocketMessageType",
    "Socket",
    "SocketEndpoint",
    "SocketName",
    "SocketOpener",
    "SocketProtocol",
    "SocketTransport",
    "SocketConnectionStream",
)


def validate(  # noqa: C901, PLR0912 -- one branch per schema form
    ir: ClientIr,
    view: NamespaceViewNode,
    *,
    client_name: str,
) -> None:
    nodes = view.children
    if not ir.connections and not ir.dedicated_only:
        raise UnsupportedSchemaError(
            "A WebSocket client requires at least one WebSocket connection in OpenRPC"
        )
    invalid = [
        connection.name
        for connection in ir.connections
        if connection.transport is None or connection.transport.type != "websocket"
    ]
    if invalid:
        raise UnsupportedSchemaError(
            "WebSocket generation requires websocket transport descriptors for: "
            + ", ".join(invalid)
        )
    if len(ir.connections) > 1:
        unassigned = [
            item.wire_name
            for item in chain[RouteDecl | MessageStreamDecl](
                ir.operations, ir.message_streams
            )
            if item.connection is None
        ]
        if unassigned:
            raise UnsupportedSchemaError(
                "Operations must select one of the declared connections: "
                + ", ".join(unassigned)
            )
    _assert_class_name(client_name, "client_name")
    assert_unique_names(
        "schemas",
        (
            NameBinding(declaration.name, pascal_case(declaration.name))
            for declaration in ir.declarations
        ),
    )
    for declaration in ir.declarations:
        generated_name = schema_name(declaration.name)
        if generated_name in _RUNTIME_NAMES:
            raise UnsupportedSchemaError(
                f"Schema {declaration.name!r} collides with runtime import "
                f"{generated_name!r}"
            )
    for model in ir.models:
        assert_unique_names(
            f"model {model.name}",
            (
                NameBinding(field.name, model_field_name(field.name))
                for field in model.fields
            ),
        )
    for route in ir.operations:
        assert_unique_names(
            f"method {route.wire_name}",
            (
                NameBinding(parameter.name, identifier(parameter.name))
                for parameter in route.params
            ),
        )
    for dedicated in chain[BinaryStreamDecl | SocketDecl](
        ir.binary_streams, ir.sockets
    ):
        inputs = [item.name for item in dedicated.call_variables]
        inputs.extend(item.name for item in dedicated.query)
        assert_unique_names(
            f"connection {dedicated.wire_name}",
            (
                NameBinding("<receiver>", "self"),
                *(NameBinding(name, identifier(name)) for name in inputs),
            ),
        )
    client_members = [
        NameBinding("<client.aclose>", "aclose"),
        NameBinding("<client.closed>", "closed"),
        NameBinding("<client.state>", "state"),
        NameBinding("<client.states>", "states"),
        NameBinding("<client.dropped_stream_messages>", "dropped_stream_messages"),
        NameBinding("<client.with_transports>", "with_transports"),
        *(NameBinding(node.segment, identifier(node.segment)) for node in nodes),
        *(
            NameBinding(route.wire_name, identifier(route.operation_name))
            for route in view.operations
        ),
        *(
            NameBinding(event.wire_name, identifier(event.operation_name))
            for event in view.message_streams
        ),
        *(
            NameBinding(stream.wire_name, identifier(stream.operation_name))
            for stream in view.streams
        ),
        *(
            NameBinding(socket.wire_name, identifier(socket.operation_name))
            for socket in view.sockets
        ),
    ]
    client_members.append(NameBinding("<client.connect>", "connect"))
    connect_options = [
        *(NameBinding(f"<connect.{option}>", option) for option in _CONNECT_OPTIONS),
        *(
            NameBinding(variable.name, identifier(variable.name))
            for variable in connect_variables(ir)
        ),
    ]
    if len(ir.connections) == 1:
        connect_options.append(NameBinding("<connect.url>", "url"))
    if ir.binary_streams:
        connect_options.append(
            NameBinding("<connect.stream_socket_factory>", "stream_socket_factory")
        )
    if ir.sockets:
        connect_options.append(
            NameBinding(
                "<connect.socket_connection_factory>", "socket_connection_factory"
            )
        )
    assert_unique_names("connect options", connect_options)
    assert_unique_names("root client", client_members)
    _assert_unique_package_exports(ir, nodes, client_name=client_name)
    validate_namespace_names(nodes, identifier)
    assert_unique_names(
        "Python WebSocket route constants",
        [
            *(
                NameBinding(route.wire_name, route.method_member)
                for route in ir.operations
            ),
            *(
                NameBinding(stream.wire_name, constant(stream.wire_name))
                for stream in ir.message_streams
            ),
        ],
    )
    for node in nodes:
        assert_unique_names(
            f"Python namespace module {identifier(node.segment)!r}",
            (
                NameBinding(".".join(item.path), api_class_name(item.path))
                for item in walk_namespaces((node,))
            ),
        )
    assert_unique_names(
        "connections",
        (
            NameBinding(connection.name, identifier(connection.name))
            for connection in ir.connections
        ),
    )
    assert_unique_names(
        "binary streams",
        (
            NameBinding(stream.name, identifier(stream.name))
            for stream in ir.binary_streams
        ),
    )
    assert_unique_names(
        "sockets",
        (NameBinding(socket.name, identifier(socket.name)) for socket in ir.sockets),
    )
    for connection in ir.connections:
        assert_unique_names(
            f"connection {connection.name}",
            (
                NameBinding(variable.name, identifier(variable.name))
                for variable in connection.variables
            ),
        )


class ModelNamespaceCollision(UnsupportedSchemaError):
    pass


def _assert_unique_package_exports(
    ir: ClientIr,
    nodes: tuple[NamespaceViewNode, ...],
    *,
    client_name: str,
) -> None:
    exports: list[NameBinding] = [NameBinding("<client>", client_name)]
    exports.extend(NameBinding("<runtime>", name) for name in _PACKAGE_EXPORTS)
    if ir.connections:
        exports.extend(
            NameBinding("<endpoints>", name) for name in ("Endpoint", "ConnectionName")
        )
        exports.append(NameBinding("<endpoints>", "endpoints"))
    exports.append(NameBinding("<transport>", "WebSocketTransport"))
    if ir.binary_streams:
        exports.extend(NameBinding("<streams>", name) for name in _STREAM_EXPORTS)
        exports.append(NameBinding("<streams>", "streams"))
    if ir.sockets:
        exports.extend(NameBinding("<sockets>", name) for name in SOCKET_EXPORTS)
        exports.append(NameBinding("<sockets>", "sockets"))
        exports.extend(
            NameBinding("<streams>", name)
            for name in _STREAM_EXPORTS
            if name.startswith("WebSocket")
        )
    if ir.declarations:
        exports.append(NameBinding("<models>", "models"))
    models = {}
    for model in ir.declarations:
        name = schema_name(model.name)
        models[name] = model.name
        exports.append(NameBinding(model.name, name))
    for node in nodes:
        namespace = ".".join(node.path)
        name = api_class_name(node.path)
        if name in models:
            raise ModelNamespaceCollision(
                f"WebSocket namespace {namespace!r} and model {models[name]!r} "
                f"both export {name!r}"
            )
        exports.append(NameBinding(namespace, name))
    exports.extend(
        NameBinding(code, f"{schema_name(code)}Error") for code in named_error_codes(ir)
    )
    assert_unique_names("package exports", exports)


def _assert_class_name(value: str, option: str) -> None:
    if not value.isidentifier() or keyword.iskeyword(value):
        raise UnsupportedSchemaError(
            f"{option} must be a valid Python identifier: {value!r}"
        )


_RUNTIME_NAMES = frozenset(
    {
        "ApiError",
        "ValidationIssue",
        "Problem",
        "ProblemError",
        "ProtocolError",
        "TransportError",
        "AsyncIterator",
        "WebSocketClientCore",
        "WebSocketOptions",
        "WebSocketAdapter",
        "WebSocketStateHandler",
        "WebSocketStream",
        "WebSocketConnectionState",
        "WebSocketStreamInfo",
        "WebSocketStreamOverflowHandler",
        "WebSocketClientCall",
        "WebSocketClientCallOutcome",
        "WebSocketRemoteError",
        "ClientTransport",
        "Self",
        "TypeAdapter",
        "UNSET",
        "UnsetType",
    }
)
