from fastapi_canon.websockets.codegen.bindings import bind_sockets
from fastapi_canon.websockets.codegen.ir import ClientIr, UnsupportedSchemaError
from fastapi_canon.websockets.codegen.names import client_view, pascal_case
from fastapi_canon.websockets.codegen.options import PythonClientOptions

from .client import render_api, render_client
from .exports import render_namespaces_init, render_package_init
from .modules import (
    render_bindings,
    render_endpoints,
    render_errors,
    render_models,
    render_routes,
    render_sockets,
    render_streams,
)
from .naming import api_file, identifier
from .runtime import render_runtime, render_websocket_transport
from .validation import validate


def render_files(
    ir: ClientIr,
    options: PythonClientOptions,
    *,
    shared_models: frozenset[str] | None = None,
) -> dict[str, str]:
    view = client_view(ir, api_root=options.api_root, api_names=options.api_names)
    client_name = _client_name(ir, options)
    validate(ir, view, options=options, client_name=client_name)
    bound = bind_sockets(
        ir.sockets, options.bindings, "python", contract=options.contract
    )
    files = {
        "__init__.py": render_package_init(ir, options, client_name, nodes=view.nodes),
        **render_runtime(ir, options, app_sdk=shared_models is not None),
        "client.py": render_client(
            ir,
            view,
            app_sdk=shared_models is not None,
            options=options,
            client_name=client_name,
            bound=bound,
        ),
    }
    if ir.declarations:
        files["models.py"] = render_models(
            ir, options, shared_models if shared_models is not None else frozenset()
        )
    if ir.operations or ir.notifications:
        files["routes.py"] = render_routes(ir, options)
    files["errors.py"] = render_errors(ir, options)
    if ir.servers:
        files["endpoints.py"] = render_endpoints(ir, options)
    if ir.binary_streams:
        files["streams.py"] = render_streams(ir, options)
    if ir.sockets:
        files["sockets.py"] = render_sockets(ir, options)
    if bound:
        files.update(render_bindings(options, bound))
    if options.with_transport == "websocket":
        files["transport.py"] = render_websocket_transport(options)
    if view.nodes:
        files["namespaces/__init__.py"] = render_namespaces_init(view.nodes, options)
        for node in view.nodes:
            files[api_file(node)] = render_api(node, ir, options, bound=bound)
    for name, content in options.extra_files.items():
        if name != identifier(name.removesuffix(".py")) + ".py":
            raise UnsupportedSchemaError(f"Invalid extra Python file name: {name!r}")
        if name in files:
            raise UnsupportedSchemaError(
                f"Extra file conflicts with generated file: {name}"
            )
        files[name] = content
    return files


def _client_name(ir: ClientIr, options: PythonClientOptions) -> str:
    return options.client_name or f"{pascal_case(ir.title)}Client"
