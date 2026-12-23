from itertools import chain
from typing import Any

from fastapi_canon.codegen.errors import UnsupportedContractError
from fastapi_canon.codegen.generators import TargetConfig
from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.sse.codegen import Contract, PythonModels

from .http import PythonMethod, mapping, python_string
from .transports import PROBLEM_EXPORTS, PythonTransports, exports, stream_transport


def render_transports(
    target: TargetConfig,
    documents: dict[str, Any],
    *,
    streams: Contract,
    models: PythonModels,
    catalog: SdkModels,
) -> PythonTransports:
    transports = PythonTransports()
    stream_transport(transports, target, contract=streams, models=models)
    if "openrpc" in documents:
        websocket_transport(
            transports, target, documents["openrpc"], models=models, catalog=catalog
        )
    return transports


def websocket_transport(
    transports: PythonTransports,
    target: TargetConfig,
    document: dict[str, Any],
    *,
    models: PythonModels,
    catalog: SdkModels,
) -> None:
    from fastapi_canon.websockets.codegen import (
        PythonClientOptions,
    )
    from fastapi_canon.websockets.codegen import (
        build_ir as websocket_ir,
    )
    from fastapi_canon.websockets.codegen.ir import (
        BinaryStreamDecl,
        NotificationDecl,
        RouteDecl,
        SocketDecl,
        connect_variables,
    )
    from fastapi_canon.websockets.codegen.names import pascal_case
    from fastapi_canon.websockets.codegen.python import (
        python_identifier,
        python_path,
        render_files,
        variable_annotation,
    )

    ir = websocket_ir(catalog.transport_document(document, websocket=True))
    if not (ir.operations or ir.notifications or ir.binary_streams or ir.sockets):
        return
    if not ir.servers and not ir.dedicated_only:
        raise UnsupportedContractError(
            "The app SDK needs a server in the OpenRPC contract"
        )
    transports.flags.add("websocket")
    if ir.dedicated_only:
        transports.flags.add("dedicated_only")
    if any(v.name == "baseUrl" for v in connect_variables(ir)):
        transports.flags.add("websocket_base")
    if ir.sockets:
        transports.flags.add("sockets")
    shared = frozenset(models.declarations.keys() & catalog.websocket_names().keys())
    files = render_files(
        ir,
        PythonClientOptions(
            package=target.package + ".websocket",
            client_name="WebSocketClient",
        ),
        shared_models=shared,
    )
    files["internal/problem.py"] = exports(f"{target.package}.problem", PROBLEM_EXPORTS)
    for name, text in files.items():
        transports.files[f"websocket/{name}"] = text
    exported = {
        d.name: pascal_case(d.name) for d in ir.declarations if d.name not in shared
    }
    transports.websocket_exports.update(exported)
    for op in chain[RouteDecl | NotificationDecl | BinaryStreamDecl | SocketDecl](
        ir.operations, ir.notifications, ir.binary_streams, ir.sockets
    ):
        path = python_path(op)
        session: tuple[str, ...] = ()
        if isinstance(op, RouteDecl | NotificationDecl) and op.session:
            session = path[: len(op.session.split("."))]
            transports.flags.add("sessions")
        transports.methods.append(
            PythonMethod(
                source="websocket:" + op.wire_name,
                path=path if len(path) > 1 else ("websocket", *path),
                binding=("websocket." if session else "ctx.websocket.")
                + ".".join(path),
                session=session,
                url=PythonMethod(
                    source="websocket:" + op.wire_name,
                    path=path,
                    socket=op.wire_name,
                    imports=frozenset(
                        {"Literal"} if any(v.enum for v in op.call_variables) else ()
                    ),
                    signature=tuple(
                        f"{python_identifier(v.name)}: {variable_annotation(v)}"
                        + ("" if v.required else " | None = None")
                        for v in op.call_variables
                    ),
                    arguments=(
                        mapping(
                            "",
                            [
                                f"{python_string(v.name)}: {python_identifier(v.name)}"
                                for v in op.call_variables
                            ],
                        ),
                    ),
                )
                if isinstance(op, SocketDecl)
                else None,
            )
        )
