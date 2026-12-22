from __future__ import annotations

import keyword
from itertools import chain

from fastapi_canon.websockets.codegen.ir import (
    ClientIr,
    NotificationDecl,
    RouteDecl,
    UnsupportedSchemaError,
    connect_variables,
)
from fastapi_canon.websockets.codegen.names import (
    ClientView,
    NameBinding,
    NamespaceViewNode,
    assert_unique_names,
    pascal_case,
    validate_namespace_names,
    walk_namespaces,
)
from fastapi_canon.websockets.codegen.options import PythonClientOptions

from .naming import (
    api_class_name,
    identifier,
    model_field_name,
    named_error_codes,
    schema_name,
)

_CONNECT_OPTIONS = (
    "middleware",
    "retry_attempts",
    "retry_attempt_timeout",
    "eager",
    "notification_queue_size",
    "request_timeout",
    "servers",
    "socket_factory",
    "reconnect_max_attempts",
    "reconnect_should_retry",
    "reconnect_random",
    "on_state_change",
    "on_overflow",
)


_PACKAGE_EXPORTS = (
    "RpcTransport",
    "RpcClientMiddleware",
    "RpcClientCall",
    "RpcClientCallOutcome",
    "RpcClientError",
    "RpcConnectionState",
    "RpcNotificationOverflowHandler",
    "RpcConnectError",
    "RpcConnectionLostError",
    "RpcNotificationValidationError",
    "RpcRemoteError",
    "RpcRequestTimeoutError",
    "RpcResponseValidationError",
    "RpcTransportError",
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
    "BinaryWebSocketStream",
    "RpcStreamClosed",
    "RpcStreamFailed",
    "RpcStreamRefused",
    "RpcStreamsUnavailableError",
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


def validate(
    ir: ClientIr,
    view: ClientView,
    *,
    options: PythonClientOptions,
    client_name: str,
) -> None:
    nodes = view.nodes
    if options.with_transport not in {None, "websocket"}:
        raise UnsupportedSchemaError("with_transport must be None or 'websocket'")
    if options.with_transport == "websocket":
        if not ir.servers and not ir.dedicated_only:
            raise UnsupportedSchemaError(
                "with_transport='websocket' requires at least one OpenRPC server"
            )
        invalid = [
            server.name
            for server in ir.servers
            if server.transport is None or server.transport.type != "websocket"
        ]
        if invalid:
            raise UnsupportedSchemaError(
                "WebSocket generation requires websocket transport descriptors for: "
                + ", ".join(invalid)
            )
        if len(ir.servers) > 1:
            unassigned = [
                item.rpc_name
                for item in chain[RouteDecl | NotificationDecl](
                    ir.operations, ir.notifications
                )
                if item.server is None
            ]
            if unassigned:
                raise UnsupportedSchemaError(
                    "Routes need a server when generating multiple WebSocket "
                    "connections: " + ", ".join(unassigned)
                )
    _assert_class_name(client_name, "client_name")
    _assert_class_name(options.base_model_name, "base_model_name")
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
            f"method {route.rpc_name}",
            (
                NameBinding(parameter.name, identifier(parameter.name))
                for parameter in route.params
            ),
        )
    client_members = [
        NameBinding("<client.close>", "close"),
        NameBinding("<client.closed>", "closed"),
        NameBinding("<client.state>", "state"),
        NameBinding("<client.states>", "states"),
        NameBinding("<client.dropped_notifications>", "dropped_notifications"),
        NameBinding("<client.from_transport>", "from_transport"),
        *(
            NameBinding(node.source_path[-1], identifier(node.segment))
            for node in nodes
        ),
        *(
            NameBinding(route.rpc_name, identifier(route.operation_name))
            for route in view.root_operations
        ),
        *(
            NameBinding(event.rpc_name, identifier(event.operation_name))
            for event in view.root_notifications
        ),
        *(
            NameBinding(stream.rpc_name, identifier(stream.operation_name))
            for stream in view.root_streams
        ),
        *(
            NameBinding(socket.rpc_name, identifier(socket.operation_name))
            for socket in view.root_sockets
        ),
    ]
    if ir.servers:
        client_members.extend(
            [
                NameBinding("<client.from_transports>", "from_transports"),
                NameBinding("<client.from_transport_map>", "from_transport_map"),
            ]
        )
    if options.with_transport == "websocket":
        client_members.append(NameBinding("<client.connect>", "connect"))
        connect_options = [
            *(NameBinding(option, option) for option in _CONNECT_OPTIONS),
            *(
                NameBinding(variable.name, identifier(variable.name))
                for variable in connect_variables(ir)
            ),
        ]
        if len(ir.servers) == 1:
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
    _assert_unique_package_exports(ir, options, nodes, client_name=client_name)
    validate_namespace_names(nodes, identifier)
    for node in nodes:
        assert_unique_names(
            f"Python namespace module {identifier(node.segment)!r}",
            (
                NameBinding(".".join(item.source_path), api_class_name(item.path))
                for item in walk_namespaces((node,))
            ),
        )
    assert_unique_names(
        "servers",
        (NameBinding(server.name, identifier(server.name)) for server in ir.servers),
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
    for server in ir.servers:
        assert_unique_names(
            f"server {server.name}",
            (
                NameBinding(variable.name, identifier(variable.name))
                for variable in server.variables
            ),
        )


def _assert_unique_package_exports(
    ir: ClientIr,
    options: PythonClientOptions,
    nodes: tuple[NamespaceViewNode, ...],
    *,
    client_name: str,
) -> None:
    exports: list[NameBinding] = [NameBinding("<client>", client_name)]
    exports.extend(NameBinding("<runtime>", name) for name in _PACKAGE_EXPORTS)
    if ir.servers:
        exports.extend(
            NameBinding("<endpoints>", name) for name in ("Endpoint", "ServerName")
        )
        exports.append(NameBinding("<endpoints>", "endpoints"))
    if options.with_transport == "websocket":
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
            if name.startswith("Rpc")
        )
    if ir.declarations:
        exports.append(NameBinding("<models>", "models"))
    exports.extend(
        NameBinding(declaration.name, schema_name(declaration.name))
        for declaration in ir.declarations
    )
    exports.extend(
        NameBinding(".".join(node.source_path), api_class_name(node.path))
        for node in nodes
    )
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
        "Problem",
        "ProblemError",
        "ProtocolError",
        "TransportError",
        "AsyncIterator",
        "RpcClientCore",
        "RpcStream",
        "RpcConnectionState",
        "RpcNotificationOverflowHandler",
        "RpcClientCall",
        "RpcClientCallOutcome",
        "RpcRemoteError",
        "RpcTransport",
        "Self",
        "TypeAdapter",
        "UNSET",
        "UnsetType",
    }
)
