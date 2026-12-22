from itertools import chain
from typing import Any

from fastapi_canon.codegen.errors import UnsupportedContractError
from fastapi_canon.codegen.generators import TargetConfig
from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.sse.codegen import Contract, PythonModels

from .http import PythonMethod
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
        rpc_transport(
            transports, target, documents["openrpc"], models=models, catalog=catalog
        )
    return transports


def rpc_transport(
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
        build_ir as rpc_ir,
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
        python_path,
        render_files,
    )

    ir = rpc_ir(catalog.transport_document(document, rpc=True))
    if not (ir.operations or ir.notifications or ir.binary_streams or ir.sockets):
        return
    if not ir.servers and not ir.dedicated_only:
        raise UnsupportedContractError(
            "The app SDK needs a server in the OpenRPC contract"
        )
    transports.flags.add("rpc")
    if ir.dedicated_only:
        transports.flags.add("dedicated_only")
    if any(v.name == "baseUrl" for v in connect_variables(ir)):
        transports.flags.add("rpc_base")
    shared = frozenset(models.declarations.keys() & catalog.rpc_names().keys())
    files = render_files(
        ir,
        PythonClientOptions(
            package=target.package + ".rpc",
            client_name="RpcClient",
            with_transport="websocket",
        ),
        shared_models=shared,
    )
    files["internal/problem.py"] = exports(f"{target.package}.problem", PROBLEM_EXPORTS)
    for name, text in files.items():
        transports.files[f"rpc/{name}"] = text
    exported = {
        d.name: pascal_case(d.name) for d in ir.declarations if d.name not in shared
    }
    transports.rpc_exports.update(exported)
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
                source="rpc:" + op.rpc_name,
                path=path if len(path) > 1 else ("rpc", *path),
                binding=("rpc." if session else "ctx.rpc.") + ".".join(path),
                session=session,
            )
        )
