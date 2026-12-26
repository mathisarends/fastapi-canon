from __future__ import annotations

from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi_canon.codegen import TargetConfig, UnsupportedContractError
from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.codegen.openapi import PythonModels
from fastapi_canon.sse.codegen import Contract

from .http import PythonMethod, mapping, python_string
from .transports import PROBLEM_EXPORTS, PythonTransports, exports, stream_transport

if TYPE_CHECKING:
    from fastapi_canon.websockets.codegen.ir import SocketDecl


def render_transports(
    target: TargetConfig,
    documents: dict[str, Any],
    *,
    streams: Contract,
    contract: Path,
    models: PythonModels,
    catalog: SdkModels,
) -> PythonTransports:
    transports = PythonTransports()
    stream_transport(transports, target, contract=streams, models=models)
    if "openrpc" in documents:
        websocket_transport(
            transports,
            target,
            documents["openrpc"],
            contract=contract,
            models=models,
            catalog=catalog,
        )
    return transports


def websocket_transport(
    transports: PythonTransports,
    target: TargetConfig,
    document: dict[str, Any],
    *,
    contract: Path,
    models: PythonModels,
    catalog: SdkModels,
) -> None:
    from fastapi_canon.codegen import pascal_case  # noqa: PLC0415 -- load the generator only when used
    from fastapi_canon.websockets.codegen import (  # noqa: PLC0415 -- load the generator only when used
        PythonClientOptions,
        build_ir as websocket_ir,
    )
    from fastapi_canon.websockets.codegen.ir import (  # noqa: PLC0415 -- load the generator only when used
        BinaryStreamDecl,
        MessageStreamDecl,
        RouteDecl,
        SocketDecl,
        connect_variables,
        named_error_codes,
    )
    from fastapi_canon.websockets.codegen.options import load_binding  # noqa: PLC0415 -- load the generator only when used
    from fastapi_canon.websockets.codegen.python import (  # noqa: PLC0415 -- load the generator only when used
        python_path,
        render_files,
        variable_annotation,
    )

    ir = websocket_ir(catalog.transport_document(document, websocket=True))
    if ir.empty:
        return
    if not ir.connections and not ir.dedicated_only:
        raise UnsupportedContractError(
            "The app SDK needs a WebSocket connection in the OpenRPC contract"
        )
    transports.flags.add("websocket")
    if ir.dedicated_only:
        transports.flags.add("dedicated_only")
    if any(v.name == "baseUrl" for v in connect_variables(ir)):
        transports.flags.add("websocket_base")
    if ir.binary_streams:
        transports.flags.add("binary")
    if ir.sockets:
        transports.flags.add("sockets")
    shared = frozenset(models.declarations.keys() & catalog.websocket_names().keys())
    transports.websocket_errors = tuple(
        pascal_case(code) + "Error" for code in named_error_codes(ir)
    )
    files = render_files(
        ir,
        PythonClientOptions(
            package=target.package + ".websocket",
            client_name="WebSocketClient",
            bindings=tuple(map(load_binding, target.bindings)),
            contract=contract,
        ),
        shared_models=shared,
    )
    files["internal/problem.py"] = exports("...problem", PROBLEM_EXPORTS)
    for name, text in files.items():
        transports.files[f"websocket/{name}"] = text
    exported = {
        d.name: pascal_case(d.name) for d in ir.declarations if d.name not in shared
    }
    transports.websocket_exports.update(exported)
    path_variables = {
        connection.name: {
            variable.name: variable_annotation(variable)
            for variable in connection.call_variables
        }
        for connection in ir.connections
    }
    for op in chain[RouteDecl | MessageStreamDecl | BinaryStreamDecl | SocketDecl](
        ir.operations, ir.message_streams, ir.binary_streams, ir.sockets
    ):
        path = python_path(op)
        session: tuple[str, ...] = ()
        connection = ""
        if isinstance(op, RouteDecl | MessageStreamDecl) and op.session:
            session = path[: len(op.session.split("."))]
            connection = op.connection or ""
            transports.flags.add("sessions")
        transports.methods.append(
            PythonMethod(
                source="websocket:" + op.wire_name,
                path=path,
                binding=("websocket." if session else "ctx.websocket.")
                + ".".join(path),
                session=session,
                connection=connection,
                path_variables=path_variables.get(connection, {}),
                url=_url_method(op, path) if isinstance(op, SocketDecl) else None,
            )
        )


def _url_method(op: SocketDecl, path: tuple[str, ...]) -> PythonMethod:
    from fastapi_canon.codegen import python_identifier as parameter  # noqa: PLC0415 -- load the generator only when used
    from fastapi_canon.websockets.codegen.python import (  # noqa: PLC0415 -- load the generator only when used
        Imports,
        query_parameter,
        variable_annotation,
    )

    imports = Imports()
    if any(variable.enum for variable in op.call_variables):
        imports.add("typing", "Literal")
    signature = (
        *(
            f"{parameter(v.name)}: {variable_annotation(v)}"
            + ("" if v.required else " | None = None")
            for v in op.call_variables
        ),
        *(query_parameter(item, imports) for item in op.query),
    )
    groups = (op.call_variables, op.query) if op.query else (op.call_variables,)
    return PythonMethod(
        source="websocket:" + op.wire_name,
        path=path,
        socket=op.wire_name,
        signature=signature,
        annotations=imports.names,
        arguments=tuple(
            mapping(
                "",
                [f"{python_string(i.name)}: {parameter(i.name)}" for i in group],
            )
            for group in groups
        ),
    )
