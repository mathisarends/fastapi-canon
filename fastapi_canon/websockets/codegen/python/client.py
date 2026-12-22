from __future__ import annotations

from collections.abc import Iterable, Mapping
from itertools import chain

from fastapi_canon.websockets.codegen.bindings import SocketBinding, SocketProtocolName
from fastapi_canon.websockets.codegen.ir import (
    ClientIr,
    NotificationDecl,
    RouteDecl,
    SocketDecl,
    connect_variables,
)
from fastapi_canon.websockets.codegen.names import (
    ClientView,
    NamespaceViewNode,
    walk_namespaces_postorder,
)
from fastapi_canon.websockets.codegen.options import PythonClientOptions
from fastapi_canon.websockets.codegen.templating import render_template

from .annotations import parameter_annotation, type_annotation
from .filters import socket_binding, template_filters
from .naming import (
    api_class_name,
    constant,
    model_names,
    namespaces_module,
    schema_name,
)
from .source import Imports, collapse_blank_lines, render_module, runtime_module


def render_api(
    root: NamespaceViewNode,
    ir: ClientIr,
    options: PythonClientOptions,
    *,
    bound: Mapping[SocketProtocolName, SocketBinding],
) -> str:
    imports = Imports()
    imports.add(runtime_module(options), "RpcClientCore")
    nodes = tuple(walk_namespaces_postorder((root,)))
    if any(node.streams for node in nodes):
        imports.add("contextlib", "AbstractAsyncContextManager")
        imports.add(
            f"{options.package}.streams",
            "BINARY_STREAMS",
            "BinaryStreamName",
            "open_binary_stream",
            "resolve_stream_endpoint",
        )
    sockets = list(chain.from_iterable(node.sockets for node in nodes))
    if sockets:
        _add_socket_imports(imports, options, sockets, bound=bound)
    for node in nodes:
        for route in node.operations:
            _add_operation_imports(route, imports, options)
        for event in node.notifications:
            _add_notification_imports(event, imports, options)
    body = render_template(
        "python/api.py.j2",
        filters=template_filters(imports, options, bound).mapping(),
        nodes=nodes,
    )
    body = collapse_blank_lines(body)
    return render_module(options, imports, body)


def render_client(
    ir: ClientIr,
    view: ClientView,
    *,
    app_sdk: bool,
    options: PythonClientOptions,
    client_name: str,
    bound: Mapping[SocketProtocolName, SocketBinding],
) -> str:
    nodes = view.nodes
    root_operations = view.root_operations
    root_events = view.root_notifications
    root_streams = view.root_streams
    root_sockets = view.root_sockets
    imports = Imports()
    imports.add_module("asyncio")
    imports.add("collections.abc", "Iterable", "Mapping")
    imports.add("typing", "Self")
    imports.add(
        runtime_module(options),
        "RpcClientCore",
        "RpcClientMiddleware",
        "RpcConnectionState",
        "RpcNotificationOverflowHandler",
        "RpcTransport",
        "RpcTransportSource",
    )
    if ir.binary_streams:
        imports.add(f"{options.package}.streams", "BinaryStreamOpener")
        if root_streams:
            imports.add("contextlib", "AbstractAsyncContextManager")
            imports.add(
                f"{options.package}.streams",
                "BINARY_STREAMS",
                "BinaryStreamName",
                "open_binary_stream",
                "resolve_stream_endpoint",
            )
        if options.with_transport == "websocket":
            imports.add(
                f"{options.package}.streams",
                "BinaryStreamEndpoint",
                "BinaryStreamTransport",
                "BinaryWebSocketFactory",
                "BinaryWebSocketStream",
            )
    if ir.sockets:
        imports.add(f"{options.package}.sockets", "SocketOpener")
        if root_sockets:
            _add_socket_imports(imports, options, root_sockets, bound=bound)
        if options.with_transport == "websocket":
            imports.add(
                f"{options.package}.sockets",
                "SocketEndpoint",
                "SocketTransport",
                "SocketConnectionFactory",
                "SocketConnectionStream",
            )
    if ir.servers:
        imports.add(f"{options.package}.endpoints", "ServerName")
    if options.with_transport == "websocket":
        if app_sdk:
            imports.add(
                options.package.rpartition(".")[0] + ".auth",
                "AuthContext",
                "AuthSession",
            )
        imports.add("collections.abc", "Awaitable", "Callable")
        imports.add(runtime_module(options), "ClientConnection", "RpcTransportPool")
        if ir.servers:
            imports.add(
                f"{options.package}.endpoints",
                "Endpoint",
                "resolve_endpoints",
            )
        imports.add(
            f"{options.package}.transport",
            "WebSocketFactory",
            "WebSocketTransport",
        )
    for node in nodes:
        imports.add(namespaces_module(options), api_class_name(node.path))
    for route in root_operations:
        _add_operation_imports(route, imports, options)
    for event in root_events:
        _add_notification_imports(event, imports, options)
    body = render_template(
        "python/client.py.j2",
        app_sdk=app_sdk,
        filters=template_filters(imports, options, bound).mapping(),
        client_name=client_name,
        servers=ir.servers,
        variables=connect_variables(ir),
        nodes=nodes,
        operations=root_operations,
        notifications=root_events,
        streams=root_streams,
        binary_streams=ir.binary_streams,
        root_sockets=root_sockets,
        sockets=ir.sockets,
        request_metadata=ir.request_metadata,
        with_websocket=options.with_transport == "websocket",
    )
    return render_module(options, imports, body)


def _add_socket_imports(
    imports: Imports,
    options: PythonClientOptions,
    sockets: Iterable[SocketDecl],
    *,
    bound: Mapping[SocketProtocolName, SocketBinding],
) -> None:
    imports.add("contextlib", "AbstractAsyncContextManager")
    imports.add(
        f"{options.package}.sockets",
        "SOCKETS",
        "SocketName",
        "open_socket",
        "resolve_socket_endpoint",
    )
    for socket in sockets:
        for message in (socket.client_message, socket.server_message):
            if message is not None:
                imports.add(f"{options.package}.models", *model_names(message))
        binding = socket_binding(socket, bound)
        if binding is None:
            imports.add(f"{options.package}.sockets", "Socket")
        else:
            imports.add(
                f"{options.package}.bindings",
                f"{binding.module} as _socket_binding_{binding.module}",
            )


def _add_notification_imports(
    event: NotificationDecl, imports: Imports, options: PythonClientOptions
) -> None:
    if event.subscription:
        imports.add(runtime_module(options), "RpcStream")
    else:
        imports.add("collections.abc", "AsyncIterator")
    imports.add(f"{options.package}.models", *model_names(event.payload))
    if event.params_model is not None:
        imports.add(f"{options.package}.models", schema_name(event.params_model))
    for parameter in event.params:
        imports.add(f"{options.package}.models", *model_names(parameter.type))
        parameter_annotation(
            parameter, imports, options, optional=event.params_optional
        )
    if event.params_model is not None:
        imports.add(f"{options.package}.models", schema_name(event.params_model))
    imports.add(f"{options.package}.routes", constant(event.rpc_name))
    type_annotation(event.payload, imports)


def _add_operation_imports(
    route: RouteDecl, imports: Imports, options: PythonClientOptions
) -> None:
    models = f"{options.package}.models"
    imports.add(f"{options.package}.routes", route.method_member)
    if route.params_model is not None:
        imports.add(models, schema_name(route.params_model))
    for parameter in route.params:
        imports.add(models, *model_names(parameter.type))
    imports.add(models, *model_names(route.result))
    type_annotation(route.result, imports)
    for parameter in route.params:
        parameter_annotation(
            parameter, imports, options, optional=route.params_optional
        )
