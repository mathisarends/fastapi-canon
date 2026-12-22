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
    if options.with_transport == "websocket":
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
        "RpcClientCore",
        "RpcStream",
        "RpcClientMiddleware",
        "RpcTransportSource",
        "UnsetType",
    ]
    if options.with_transport == "websocket":
        imports.add(".connection", "ClientConnection", "RpcTransportPool")
        exported.extend(["ClientConnection", "RpcTransportPool"])
    imports.add(
        ".problem",
        "Problem",
        "ProblemError",
        "ProtocolError",
        "TransportError",
        "parse_problem",
    )
    exported.extend(
        ["Problem", "ProblemError", "ProtocolError", "TransportError", "parse_problem"]
    )
    imports.add(
        ".core",
        "RpcClientCore",
        "RpcStream",
        "RpcClientMiddleware",
        "RpcTransportSource",
    )
    imports.add(
        ".errors",
        "RpcClientError",
        "RpcConnectError",
        "RpcConnectionLostError",
        "RpcNotificationValidationError",
        "RpcRemoteError",
        "RpcRequestTimeoutError",
        "RpcResponseValidationError",
        "RpcStreamClosed",
        "RpcStreamFailed",
        "RpcStreamRefused",
        "RpcStreamsUnavailableError",
        "RpcTransportError",
    )
    imports.add(
        ".metadata",
        "RpcConnectionState",
        "JsonValue",
        "RpcContractInfo",
        "RpcNotificationInfo",
        "RpcNotificationOverflowHandler",
        "RpcClientCall",
        "RpcClientCallOutcome",
        "RpcRouteInfo",
        "RpcServerInfo",
        "RpcServerVariable",
        "RpcTransportDescriptor",
        "resolve_url_template",
    )
    imports.add(".transport", "RpcTransport")
    imports.add(".unset", "UNSET", "UnsetType")
    exported.extend(
        [
            "JsonValue",
            "RpcConnectionState",
            "RpcClientError",
            "RpcConnectError",
            "RpcConnectionLostError",
            "RpcContractInfo",
            "RpcNotificationInfo",
            "RpcNotificationOverflowHandler",
            "RpcClientCall",
            "RpcClientCallOutcome",
            "RpcNotificationValidationError",
            "RpcRemoteError",
            "RpcRequestTimeoutError",
            "RpcResponseValidationError",
            "RpcRouteInfo",
            "RpcServerInfo",
            "RpcServerVariable",
            "RpcStreamClosed",
            "RpcStreamFailed",
            "RpcStreamRefused",
            "RpcStreamsUnavailableError",
            "RpcTransport",
            "RpcTransportDescriptor",
            "RpcTransportError",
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
