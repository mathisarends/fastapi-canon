from itertools import chain

from fastapi_canon.codegen import schema_name, typescript_identifier
from fastapi_canon.websockets.codegen.ir import (
    BinaryStreamDecl,
    ClientIr,
    ConnectionVariableDecl,
    MessageStreamDecl,
    ParamDecl,
    RouteDecl,
    SocketDecl,
    UnsupportedSchemaError,
    connect_variables,
)
from fastapi_canon.websockets.codegen.names import (
    NameBinding,
    NamespaceViewNode,
    assert_unique_names,
    validate_namespace_names,
    walk_namespaces,
)

from .naming import VALID_IDENTIFIER, api_class_name, route_key

_CONNECT_OPTIONS = (
    "middleware",
    "credentials",
    "retryAttempts",
    "retryAttemptTimeoutMs",
    "heartbeatIntervalMs",
    "heartbeatTimeoutMs",
    "consecutiveTimeoutLimit",
    "lazy",
    "reconnect",
    "onCredentialsExpired",
    "reconnectInitialDelayMs",
    "reconnectMaxDelayMs",
    "streamQueueSize",
    "streamOverflow",
    "requestTimeoutMs",
    "connections",
    "socketFactory",
    "reconnectMaxAttempts",
    "reconnectShouldRetry",
    "reconnectRandom",
    "onStateChange",
    "onStreamOverflow",
)


def validate(
    ir: ClientIr,
    view: NamespaceViewNode,
    *,
    client_name: str,
    app_sdk: bool,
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
    if not VALID_IDENTIFIER.fullmatch(client_name):
        raise UnsupportedSchemaError(
            f"client_name must be a valid TypeScript identifier: {client_name!r}"
        )
    _validate_exports(ir, nodes, client_name)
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
        NameBinding("<client.droppedStreamMessages>", "droppedStreamMessages"),
        *(
            NameBinding(node.segment, typescript_identifier(node.segment))
            for node in nodes
        ),
        *(
            NameBinding(route.wire_name, typescript_identifier(route.operation_name))
            for route in view.operations
        ),
        *(
            NameBinding(event.wire_name, typescript_identifier(event.operation_name))
            for event in view.message_streams
        ),
        *(
            NameBinding(stream.wire_name, typescript_identifier(stream.operation_name))
            for stream in view.streams
        ),
        *(
            NameBinding(socket.wire_name, typescript_identifier(socket.operation_name))
            for socket in view.sockets
        ),
    ]
    client_members.append(NameBinding("<client.withTransports>", "withTransports"))
    client_members.append(NameBinding("<client.connect>", "connect"))
    connect_options = [
        NameBinding("<connect.signal>", "signal"),
        *(NameBinding(f"<connect.{option}>", option) for option in _CONNECT_OPTIONS),
        *(
            NameBinding(variable.name, typescript_identifier(variable.name))
            for variable in connect_variables(ir)
        ),
    ]
    if app_sdk:
        connect_options.extend(
            NameBinding(f"<connect.{option}>", option)
            for option in ("openConnections", "renewals", "transports")
        )
    if len(ir.connections) == 1:
        connect_options.append(NameBinding("<connect.url>", "url"))
    if ir.binary_streams:
        connect_options.extend(
            [
                NameBinding("<connect.streamSocketFactory>", "streamSocketFactory"),
                NameBinding("<connect.binaryStreamQueueSize>", "binaryStreamQueueSize"),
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
    assert_unique_names(
        "TypeScript WebSocket routes",
        (NameBinding(route.wire_name, route_key(route)) for route in ir.operations),
    )
    assert_unique_names(
        "TypeScript WebSocket message streams",
        (
            NameBinding(stream.wire_name, route_key(stream))
            for stream in ir.message_streams
        ),
    )
    for node in nodes:
        assert_unique_names(
            f"TypeScript namespace module {typescript_identifier(node.segment)!r}",
            (
                NameBinding(".".join(item.path), api_class_name(item.path))
                for item in walk_namespaces((node,))
            ),
        )
    assert_unique_names(
        "connections",
        (
            NameBinding(connection.name, typescript_identifier(connection.name))
            for connection in ir.connections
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
    for op in chain[BinaryStreamDecl | SocketDecl](ir.binary_streams, ir.sockets):
        assert_unique_names(
            f"inputs to {op.wire_name}",
            (
                NameBinding(item.name, typescript_identifier(item.name))
                for item in chain[ConnectionVariableDecl | ParamDecl](
                    op.call_variables, op.query
                )
            ),
        )
    for connection in ir.connections:
        assert_unique_names(
            f"connection {connection.name}",
            (
                NameBinding(variable.name, typescript_identifier(variable.name))
                for variable in connection.variables
            ),
        )


_RUNTIME_NAMES = frozenset(
    {
        "JsonValue",
        "WebSocketTransport",
        "WebSocketFactory",
        "WebSocketOptions",
        "ApiError",
        "ValidationIssue",
        "Problem",
        "ProblemError",
        "ProtocolError",
        "TransportError",
        "WebSocketCredentials",
        "WebSocketCredentialsProvider",
        "WebSocketClientCore",
        "WebSocketStream",
        "WebSocketClientCall",
        "WebSocketClientCallOutcome",
        "WebSocketClientMiddleware",
        "WebSocketResponseValidationError",
        "WebSocketConnectionState",
        "WebSocketStreamInfo",
        "WebSocketStreamOverflowHandler",
        "WebSocketError",
        "WebSocketConnectError",
        "WebSocketConnectionLostError",
        "WebSocketRemoteError",
        "WebSocketRequestTimeoutError",
        "WebSocketRequestOptions",
        "WebSocketRouteInfo",
        "ClientTransport",
        "WebSocketTransportError",
    }
)

_STREAM_EXPORTS = (
    "WebSocketClosedError",
    "WebSocketFailedError",
    "WebSocketRefusedError",
    "WebSocketOpenerError",
)
_BINARY_EXPORTS = (
    "BinaryChannel",
    "BinaryReceiver",
    "BinarySender",
    "BinaryStreamTimeoutError",
    "BinaryInputEnd",
    "BinaryInputTransport",
    "BinaryStreamDirection",
    "BinaryStreamEndpoint",
    "BinaryStreamName",
    "BinaryStreamTransport",
    "BinaryWebSocketStream",
    "BinaryWebSocketFactory",
    "BinaryWebSocketOptions",
    "binaryStreams",
    "resolveStreamEndpoint",
)
_SOCKET_EXPORTS = (
    "Socket",
    "SocketMessage",
    "SocketMessageType",
    "SocketEndpoint",
    "SocketName",
    "SocketOpener",
    "SocketProtocol",
    "SocketTransport",
    "SocketConnectionStream",
    "SocketConnectionFactory",
    "SocketConnectionOptions",
    "sockets",
    "resolveSocketEndpoint",
)


def _validate_exports(
    ir: ClientIr, nodes: tuple[NamespaceViewNode, ...], client_name: str
) -> None:
    runtime = {*_RUNTIME_NAMES, "problemFrom", "errorFromResponse"}
    if ir.connections:
        runtime.update(("Endpoint", "ConnectionName", "endpoints", "connections"))
    if ir.operations:
        runtime.add("routes")
    if ir.message_streams:
        runtime.add("messageStreams")
    if ir.binary_streams or ir.sockets:
        runtime.update(_STREAM_EXPORTS)
    if ir.binary_streams:
        runtime.update(_BINARY_EXPORTS)
    if ir.sockets:
        runtime.update(_SOCKET_EXPORTS)
    exports = [NameBinding("<client>", client_name)]
    exports.extend(NameBinding("<runtime>", name) for name in runtime)
    exports.extend(
        NameBinding(f"namespace {node.segment}", api_class_name(node.path))
        for node in nodes
    )
    exports.extend(
        NameBinding(f"schema {item.name}", schema_name(item.name))
        for item in ir.declarations
    )
    for route in chain[RouteDecl | MessageStreamDecl](
        ir.operations, ir.message_streams
    ):
        exports.extend(
            NameBinding(f"error {error.code}", f"{schema_name(error.code)}Error")
            for error in route.errors
        )
    assert_unique_names("TypeScript package exports", exports)
