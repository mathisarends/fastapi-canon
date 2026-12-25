from fastapi_canon.codegen import problem_runtime
from fastapi_canon.websockets.codegen.ir import ClientIr
from fastapi_canon.websockets.codegen.options import PythonClientOptions
from fastapi_canon.websockets.codegen.templating import render_template

from .source import Imports, literal, render_module, runtime_module


def render_runtime(
    ir: ClientIr, options: PythonClientOptions, *, app_sdk: bool
) -> dict[str, str]:
    files = {
        "internal/__init__.py": _render_runtime_init(ir, options),
        "internal/core.py": _render_runtime_module(options, "core"),
        "internal/problem.py": render_module(
            options, Imports(), problem_runtime("python").split("\n", 1)[1]
        ),
        "internal/errors.py": _render_runtime_module(options, "errors"),
        "internal/metadata.py": _render_runtime_module(options, "metadata"),
        "internal/transport.py": _render_runtime_module(options, "transport"),
        "internal/unset.py": _render_runtime_module(options, "unset"),
    }
    files["internal/connection.py"] = _render_runtime_module(
        options,
        "connection",
        app_sdk=app_sdk,
        dedicated_only=ir.dedicated_only,
    )
    return files


def render_websocket_transport(options: PythonClientOptions) -> str:
    body = render_template(
        "python/transport.py.j2",
        runtime_module=runtime_module(options),
    ).rstrip()
    return render_module(options, Imports(), body)


def _render_runtime_init(ir: ClientIr, options: PythonClientOptions) -> str:
    imports = Imports()
    exported = [
        "UNSET",
        "WebSocketClientCore",
        "WebSocketStream",
        "WebSocketClientMiddleware",
        "WebSocketTransportSource",
        "UnsetType",
    ]
    imports.add(".connection", "ClientConnection", "WebSocketTransportPool")
    exported.extend(["ClientConnection", "WebSocketTransportPool"])
    imports.add(
        ".problem",
        "ApiError",
        "ValidationIssue",
        "Problem",
        "ProblemError",
        "ProtocolError",
        "TransportError",
        "parse_problem",
    )
    exported.extend(
        [
            "ApiError",
            "ValidationIssue",
            "Problem",
            "ProblemError",
            "ProtocolError",
            "TransportError",
            "parse_problem",
        ]
    )
    imports.add(
        ".core",
        "WebSocketClientCore",
        "WebSocketStream",
        "WebSocketClientMiddleware",
        "WebSocketTransportSource",
    )
    imports.add(
        ".errors",
        "WebSocketError",
        "WebSocketConnectError",
        "WebSocketConnectionLostError",
        "WebSocketStreamValidationError",
        "WebSocketRemoteError",
        "WebSocketRequestTimeoutError",
        "WebSocketResponseValidationError",
        "BinaryStreamTimeoutError",
        "WebSocketClosedError",
        "WebSocketFailedError",
        "WebSocketRefusedError",
        "WebSocketOpenerError",
        "WebSocketTransportError",
    )
    imports.add(
        ".metadata",
        "WebSocketConnectionState",
        "JsonValue",
        "WebSocketContractInfo",
        "WebSocketNotificationInfo",
        "WebSocketNotificationOverflowHandler",
        "WebSocketClientCall",
        "WebSocketClientCallOutcome",
        "WebSocketRouteInfo",
        "WebSocketConnectionInfo",
        "WebSocketConnectionVariable",
        "WebSocketTransportDescriptor",
        "resolve_url_template",
    )
    imports.add(".transport", "ClientTransport")
    imports.add(".unset", "UNSET", "UnsetType")
    exported.extend(
        [
            "JsonValue",
            "WebSocketConnectionState",
            "WebSocketError",
            "WebSocketConnectError",
            "WebSocketConnectionLostError",
            "WebSocketContractInfo",
            "WebSocketNotificationInfo",
            "WebSocketNotificationOverflowHandler",
            "WebSocketClientCall",
            "WebSocketClientCallOutcome",
            "WebSocketStreamValidationError",
            "WebSocketRemoteError",
            "WebSocketRequestTimeoutError",
            "WebSocketResponseValidationError",
            "WebSocketRouteInfo",
            "WebSocketConnectionInfo",
            "WebSocketConnectionVariable",
            "BinaryStreamTimeoutError",
            "WebSocketClosedError",
            "WebSocketFailedError",
            "WebSocketRefusedError",
            "WebSocketOpenerError",
            "ClientTransport",
            "WebSocketTransportDescriptor",
            "WebSocketTransportError",
            "resolve_url_template",
        ]
    )
    body = render_template(
        "python/package_init.py.j2",
        filters={"literal": literal},
        exports=sorted(exported, key=lambda name: (not name.isupper(), name)),
    ).rstrip()
    return render_module(options, imports, body)


def _render_runtime_module(
    options: PythonClientOptions,
    name: str,
    *,
    app_sdk: bool = False,
    dedicated_only: bool = False,
) -> str:
    body = render_template(
        f"python/runtime/{name}.py.j2",
        app_sdk=app_sdk,
        dedicated_only=dedicated_only,
        app_package=options.package.rpartition(".")[0],
    ).rstrip()
    return render_module(options, Imports(), body)
