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
    assert_unique_names,
    validate_namespace_names,
    walk_namespaces,
)
from fastapi_canon.websockets.codegen.options import TypeScriptClientOptions

from .naming import VALID_IDENTIFIER, api_class_name, schema_name, typescript_identifier

_CONNECT_OPTIONS = (
    "middleware",
    "credentials",
    "retryAttempts",
    "retryAttemptTimeoutMs",
    "heartbeatIntervalMs",
    "heartbeatTimeoutMs",
    "consecutiveTimeoutLimit",
    "eager",
    "notificationQueueSize",
    "requestTimeoutMs",
    "servers",
    "socketFactory",
    "reconnectMaxAttempts",
    "reconnectShouldRetry",
    "reconnectRandom",
    "onStateChange",
    "onOverflow",
)


def validate(
    ir: ClientIr,
    view: ClientView,
    *,
    options: TypeScriptClientOptions,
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
    if not VALID_IDENTIFIER.fullmatch(client_name):
        raise UnsupportedSchemaError(
            f"client_name must be a valid TypeScript identifier: {client_name!r}"
        )
    assert_unique_names(
        "schemas",
        (
            NameBinding(declaration.name, schema_name(declaration.name))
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
                NameBinding(field.name, typescript_identifier(field.name))
                for field in model.fields
            ),
        )
    client_members = [
        NameBinding("<client.close>", "close"),
        NameBinding("<client.closed>", "closed"),
        NameBinding("<client.state>", "state"),
        NameBinding("<client.states>", "states"),
        NameBinding("<client.droppedNotifications>", "droppedNotifications"),
        *(
            NameBinding(node.source_path[-1], typescript_identifier(node.segment))
            for node in nodes
        ),
        *(
            NameBinding(route.rpc_name, typescript_identifier(route.operation_name))
            for route in view.root_operations
        ),
        *(
            NameBinding(event.rpc_name, typescript_identifier(event.operation_name))
            for event in view.root_notifications
        ),
        *(
            NameBinding(stream.rpc_name, typescript_identifier(stream.operation_name))
            for stream in view.root_streams
        ),
        *(
            NameBinding(socket.rpc_name, typescript_identifier(socket.operation_name))
            for socket in view.root_sockets
        ),
    ]
    client_members.append(NameBinding("<client.withTransports>", "withTransports"))
    if options.with_transport == "websocket":
        client_members.append(NameBinding("<client.connect>", "connect"))
        connect_options = [
            NameBinding("<connect.signal>", "signal"),
            *(NameBinding(option, option) for option in _CONNECT_OPTIONS),
            *(
                NameBinding(variable.name, typescript_identifier(variable.name))
                for variable in connect_variables(ir)
            ),
        ]
        if len(ir.servers) == 1:
            connect_options.append(NameBinding("<connect.url>", "url"))
        if ir.binary_streams:
            connect_options.extend(
                [
                    NameBinding("<connect.streamSocketFactory>", "streamSocketFactory"),
                    NameBinding("<connect.streamQueueSize>", "streamQueueSize"),
                ]
            )
        if ir.sockets:
            connect_options.extend(
                [
                    NameBinding(
                        "<connect.socketConnectionFactory>", "socketConnectionFactory"
                    ),
                    NameBinding("<connect.socketQueueSize>", "socketQueueSize"),
                ]
            )
        assert_unique_names("connect options", connect_options)
    assert_unique_names("root client", client_members)
    validate_namespace_names(nodes, typescript_identifier)
    for node in nodes:
        assert_unique_names(
            f"TypeScript namespace module {typescript_identifier(node.segment)!r}",
            (
                NameBinding(".".join(item.source_path), api_class_name(item.path))
                for item in walk_namespaces((node,))
            ),
        )
    assert_unique_names(
        "servers",
        (
            NameBinding(server.name, typescript_identifier(server.name))
            for server in ir.servers
        ),
    )
    assert_unique_names(
        "binary streams",
        (
            NameBinding(stream.name, typescript_identifier(stream.name))
            for stream in ir.binary_streams
        ),
    )
    assert_unique_names(
        "sockets",
        (
            NameBinding(socket.name, typescript_identifier(socket.name))
            for socket in ir.sockets
        ),
    )
    for server in ir.servers:
        assert_unique_names(
            f"server {server.name}",
            (
                NameBinding(variable.name, typescript_identifier(variable.name))
                for variable in server.variables
            ),
        )


_RUNTIME_NAMES = frozenset(
    {
        "Problem",
        "ProblemError",
        "ProtocolError",
        "TransportError",
        "WebSocketCredentials",
        "WebSocketCredentialsProvider",
        "RpcClientCore",
        "RpcStream",
        "RpcClientCall",
        "RpcClientCallOutcome",
        "RpcClientMiddleware",
        "RpcResponseValidationError",
        "RpcConnectionState",
        "RpcNotificationOverflowHandler",
        "RpcClientError",
        "RpcConnectError",
        "RpcConnectionLostError",
        "RpcRemoteError",
        "RpcRequestTimeoutError",
        "RpcRequestOptions",
        "RpcRouteInfo",
        "RpcTransport",
        "RpcTransportError",
    }
)
