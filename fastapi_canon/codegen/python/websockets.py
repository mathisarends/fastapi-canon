from __future__ import annotations

from itertools import chain
from pathlib import Path
from typing import Any

from fastapi_canon.codegen import (
    TargetConfig,
    UnsupportedContractError,
    python_identifier as parameter,
)
from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.codegen.openapi import PythonModels
from fastapi_canon.sse.codegen import Contract
from fastapi_canon.websockets.codegen import (
    PythonClientOptions,
    build_ir as websocket_ir,
)
from fastapi_canon.websockets.codegen.ir import (
    BinaryStreamDecl,
    MessageStreamDecl,
    RouteDecl,
    SocketDecl,
    call_inputs,
    connect_variables,
)
from fastapi_canon.websockets.codegen.options import load_binding
from fastapi_canon.websockets.codegen.python import (
    Imports,
    ModelNamespaceCollision,
    input_parameter,
    python_path,
    render_files,
    type_annotation,
)

from .http import PythonMethod, mapping, python_string
from .transports import PythonTransports, stream_transport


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
        try:
            websocket_transport(
                transports,
                target,
                documents["openrpc"],
                contract=contract,
                models=models,
                catalog=catalog,
            )
        except ModelNamespaceCollision as error:
            raise ModelNamespaceCollision(
                f"{error}. Rename the model in "
                f"[codegen.targets.{target.name}.model-names]."
            ) from error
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
    files = render_files(
        ir,
        PythonClientOptions(
            package=target.package + ".websocket",
            client_name="WebSocketClient",
            bindings=tuple(map(load_binding, target.bindings)),
            contract=contract,
            keep_unknown_fields=target.unknown_fields == "keep",
        ),
        shared_models=shared,
        embedded=True,
    )
    _embed_runtime(transports, files)
    variables = {item.name: item.call_variables for item in ir.connections}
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
        imports = Imports(models_from="..websocket")
        path_variables = {
            variable.name: type_annotation(variable.type, imports)
            for variable in variables.get(connection, ())
        }
        transports.methods.append(
            PythonMethod(
                source="websocket:" + op.wire_name,
                path=path,
                binding=("websocket." if session else "ctx.websocket.")
                + ".".join(path),
                session=session,
                connection=connection,
                path_variables=path_variables,
                annotations=imports.names,
                url=_url_method(op, path) if isinstance(op, SocketDecl) else None,
            )
        )


def _url_method(op: SocketDecl, path: tuple[str, ...]) -> PythonMethod:

    imports = Imports(models_from="..websocket")
    signature = tuple(input_parameter(item, imports) for item in call_inputs(op))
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


def _embed_runtime(transports: PythonTransports, files: dict[str, str]) -> None:
    files.pop("internal/problem.py", None)
    for name, text in files.items():
        if name.startswith("internal/"):
            text = text.replace("from .problem import ", "from ...problem import ")
        if name != "models.py":
            text = text.replace("from ..models import ", "from ...contracts import ")
            text = text.replace("from .models import ", "from ..contracts import ")
        transports.files[f"websocket/{name}"] = text
