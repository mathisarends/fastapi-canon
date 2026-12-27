from __future__ import annotations

from fastapi_canon.codegen import python_identifier as identifier, schema_name
from fastapi_canon.websockets.codegen.ir import ClientIr, named_error_codes
from fastapi_canon.websockets.codegen.names import NamespaceViewNode
from fastapi_canon.websockets.codegen.options import PythonClientOptions
from fastapi_canon.websockets.codegen.templating import render_template

from .naming import api_class_name, namespaces_module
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
    embedded: bool = False,
) -> str:
    imports = Imports(relative_to=options.package)
    imports.add(
        runtime_module(options),
        "WebSocketStream",
        "WebSocketError",
        "WebSocketClientMiddleware",
        "ClientTransport",
        "WebSocketConnectionState",
        "WebSocketStreamInfo",
        "WebSocketStreamOverflowHandler",
        "WebSocketClientCall",
        "WebSocketClientCallOutcome",
        "WebSocketConnectError",
        "WebSocketConnectionLostError",
        "WebSocketStreamValidationError",
        "WebSocketRemoteError",
        "WebSocketRequestTimeoutError",
        "WebSocketResponseValidationError",
        "WebSocketTransportError",
    )
    imports.add(f"{options.package}.client", client_name)
    exported = [
        client_name,
        "WebSocketClientMiddleware",
        "ClientTransport",
        "WebSocketStream",
        "WebSocketError",
        "WebSocketConnectionState",
        "WebSocketStreamInfo",
        "WebSocketStreamOverflowHandler",
        "WebSocketClientCall",
        "WebSocketClientCallOutcome",
        "WebSocketConnectError",
        "WebSocketConnectionLostError",
        "WebSocketStreamValidationError",
        "WebSocketRemoteError",
        "WebSocketRequestTimeoutError",
        "WebSocketResponseValidationError",
        "WebSocketTransportError",
    ]
    imports.add(
        runtime_module(options),
        "ApiError",
        "ValidationIssue",
        "Problem",
        "ProblemError",
        "ProtocolError",
        "TransportError",
    )
    exported.extend(
        [
            "ApiError",
            "ValidationIssue",
            "Problem",
            "ProblemError",
            "ProtocolError",
            "TransportError",
        ]
    )
    if embedded:
        options_types = (
            "WebSocketAdapter",
            "WebSocketOptions",
            "WebSocketStateHandler",
        )
        imports.add(f"{options.package}.client", *options_types)
        exported.extend(options_types)
    error_names = [schema_name(name) + "Error" for name in named_error_codes(ir)]
    if error_names and not embedded:
        imports.add(f"{options.package}.errors", *error_names)
        exported.extend(error_names)
    declaration_names = [
        schema_name(declaration.name) for declaration in ir.declarations
    ]
    if declaration_names and not embedded:
        imports.add(options.package, "models")
        imports.add(f"{options.package}.models", *declaration_names)
        exported.extend([*declaration_names, "models"])
    if nodes:
        namespace_classes = [api_class_name(node.path) for node in nodes]
        imports.add(namespaces_module(options), *namespace_classes)
        exported.extend(namespace_classes)
    if ir.connections:
        imports.add(options.package, "endpoints")
        imports.add(f"{options.package}.endpoints", "Endpoint", "ConnectionName")
        exported.extend(["Endpoint", "ConnectionName", "endpoints"])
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
            "BinaryStreamTimeoutError",
            "WebSocketClosedError",
            "WebSocketFailedError",
            "WebSocketRefusedError",
            "WebSocketOpenerError",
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
                "BinaryStreamTimeoutError",
                "WebSocketClosedError",
                "WebSocketFailedError",
                "WebSocketRefusedError",
                "WebSocketOpenerError",
                "streams",
            ]
        )
        imports.add(f"{options.package}.streams", "BinaryWebSocketStream")
        exported.append("BinaryWebSocketStream")
    if ir.sockets:
        imports.add(options.package, "sockets")
        imports.add(f"{options.package}.sockets", *SOCKET_EXPORTS)
        exported.extend([*SOCKET_EXPORTS, "sockets"])
        stream_errors = [
            name
            for name in (
                "WebSocketClosedError",
                "WebSocketFailedError",
                "WebSocketRefusedError",
                "WebSocketOpenerError",
            )
            if name not in exported
        ]
        imports.add(runtime_module(options), *stream_errors)
        exported.extend(stream_errors)
    body = render_template(
        "python/package_init.py.j2",
        filters={"literal": literal},
        exports=sorted(exported, key=lambda name: (not name.isupper(), name)),
    ).rstrip()
    return render_module(options, imports, body)
