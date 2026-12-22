from __future__ import annotations

from fastapi_canon.websockets.codegen.ir import ClientIr, UnsupportedSchemaError
from fastapi_canon.websockets.codegen.names import NamespaceViewNode
from fastapi_canon.websockets.codegen.options import PythonClientOptions
from fastapi_canon.websockets.codegen.templating import render_template

from .naming import (
    api_class_name,
    identifier,
    named_error_codes,
    namespaces_module,
    schema_name,
)
from .source import Imports, literal, render_module, runtime_module
from .validation import SOCKET_EXPORTS


def render_namespaces_init(
    nodes: tuple[NamespaceViewNode, ...],
    options: PythonClientOptions,
) -> str:
    imports = Imports()
    exported = []
    for node in nodes:
        api_class = api_class_name(node.path)
        imports.add(f".{identifier(node.path[0])}", api_class)
        exported.append(api_class)
    body = render_template(
        "python/package_init.py.j2",
        filters={"literal": literal},
        exports=sorted(exported, key=lambda name: (not name.isupper(), name)),
    ).rstrip()
    return render_module(options, imports, body)


def render_package_init(
    ir: ClientIr,
    options: PythonClientOptions,
    client_name: str,
    *,
    nodes: tuple[NamespaceViewNode, ...],
) -> str:
    imports = Imports(relative_to=options.package)
    imports.add(
        runtime_module(options),
        "RpcStream",
        "RpcClientError",
        "RpcClientMiddleware",
        "RpcTransport",
        "RpcConnectionState",
        "RpcNotificationOverflowHandler",
        "RpcClientCall",
        "RpcClientCallOutcome",
        "RpcConnectError",
        "RpcConnectionLostError",
        "RpcNotificationValidationError",
        "RpcRemoteError",
        "RpcRequestTimeoutError",
        "RpcResponseValidationError",
        "RpcTransportError",
    )
    imports.add(f"{options.package}.client", client_name)
    exported = [
        client_name,
        "RpcClientMiddleware",
        "RpcTransport",
        "RpcStream",
        "RpcClientError",
        "RpcConnectionState",
        "RpcNotificationOverflowHandler",
        "RpcClientCall",
        "RpcClientCallOutcome",
        "RpcConnectError",
        "RpcConnectionLostError",
        "RpcNotificationValidationError",
        "RpcRemoteError",
        "RpcRequestTimeoutError",
        "RpcResponseValidationError",
        "RpcTransportError",
    ]
    imports.add(
        runtime_module(options),
        "Problem",
        "ProblemError",
        "ProtocolError",
        "TransportError",
    )
    exported.extend(["Problem", "ProblemError", "ProtocolError", "TransportError"])
    error_names = [schema_name(name) + "Error" for name in named_error_codes(ir)]
    if error_names:
        imports.add(f"{options.package}.errors", *error_names)
        exported.extend(error_names)
    declaration_names = [
        schema_name(declaration.name) for declaration in ir.declarations
    ]
    if declaration_names:
        imports.add(options.package, "models")
        imports.add(f"{options.package}.models", *declaration_names)
        exported.extend([*declaration_names, "models"])
    if nodes:
        namespace_classes = [api_class_name(node.path) for node in nodes]
        imports.add(namespaces_module(options), *namespace_classes)
        exported.extend(namespace_classes)
    if ir.servers:
        imports.add(options.package, "endpoints")
        imports.add(f"{options.package}.endpoints", "Endpoint", "ServerName")
        exported.extend(["Endpoint", "ServerName", "endpoints"])
    if options.with_transport == "websocket":
        imports.add(f"{options.package}.transport", "WebSocketTransport")
        exported.append("WebSocketTransport")
    if ir.binary_streams:
        imports.add(options.package, "streams")
        imports.add(
            f"{options.package}.streams",
            "BinaryChannel",
            "BinaryInputEnd",
            "BinaryInputTransport",
            "BinaryReceiver",
            "BinarySender",
            "BinaryStreamEndpoint",
            "BinaryStreamName",
            "BinaryStreamOpener",
            "BinaryStreamTransport",
        )
        imports.add(
            runtime_module(options),
            "RpcStreamClosed",
            "RpcStreamFailed",
            "RpcStreamRefused",
            "RpcStreamsUnavailableError",
        )
        exported.extend(
            [
                "BinaryChannel",
                "BinaryInputEnd",
                "BinaryInputTransport",
                "BinaryReceiver",
                "BinarySender",
                "BinaryStreamEndpoint",
                "BinaryStreamName",
                "BinaryStreamOpener",
                "BinaryStreamTransport",
                "RpcStreamClosed",
                "RpcStreamFailed",
                "RpcStreamRefused",
                "RpcStreamsUnavailableError",
                "streams",
            ]
        )
        if options.with_transport == "websocket":
            imports.add(f"{options.package}.streams", "BinaryWebSocketStream")
            exported.append("BinaryWebSocketStream")
    if ir.sockets:
        socket_exports = [
            name
            for name in SOCKET_EXPORTS
            if options.with_transport == "websocket" or name != "SocketConnectionStream"
        ]
        imports.add(options.package, "sockets")
        imports.add(f"{options.package}.sockets", *socket_exports)
        exported.extend([*socket_exports, "sockets"])
        stream_errors = [
            name
            for name in (
                "RpcStreamClosed",
                "RpcStreamFailed",
                "RpcStreamRefused",
                "RpcStreamsUnavailableError",
            )
            if name not in exported
        ]
        imports.add(runtime_module(options), *stream_errors)
        exported.extend(stream_errors)
    for name, module in options.extra_exports.items():
        if not name.isidentifier() or module + ".py" not in options.extra_files:
            raise UnsupportedSchemaError(
                f"Invalid extra export: {name!r} from {module!r}"
            )
        if name in exported:
            raise UnsupportedSchemaError(
                f"Extra export conflicts with generated name: {name}"
            )
        imports.add(f"{options.package}.{module}", name)
        exported.append(name)
    body = render_template(
        "python/package_init.py.j2",
        filters={"literal": literal},
        exports=sorted(exported, key=lambda name: (not name.isupper(), name)),
    ).rstrip()
    return render_module(options, imports, body)
