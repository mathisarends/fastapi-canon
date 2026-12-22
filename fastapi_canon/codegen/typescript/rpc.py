from itertools import chain
from pathlib import Path
from typing import Any

from fastapi_canon.codegen.errors import UnsupportedContractError
from fastapi_canon.codegen.schema_emitter import SharedModels

from .layout import BODY_INDENT, call
from .operations import Argument, SdkOperation, operation_doc
from .schema import SchemaTypes
from .transports import MODELS, SIGNAL, Transports, include_runtime


def rpc_transport(
    result: Transports,
    document: dict[str, Any],
    types: SchemaTypes,
    *,
    bindings: tuple[str, ...],
    contract: Path,
) -> None:
    from fastapi_canon.websockets.codegen import (
        TypeScriptClientOptions,
        build_ir,
    )
    from fastapi_canon.websockets.codegen.bindings import load_binding
    from fastapi_canon.websockets.codegen.ir import (
        BinaryStreamDecl,
        NotificationDecl,
        RouteDecl,
        SocketDecl,
        connect_variables,
        named_types,
    )
    from fastapi_canon.websockets.codegen.typescript import (
        render_files,
        rpc_method_signature,
        typescript_identifier,
    )

    document = types.models.transport_document(document, rpc=True)
    ir = build_ir(document)
    if not (ir.operations or ir.notifications or ir.binary_streams or ir.sockets):
        return
    if not ir.servers and not ir.dedicated_only:
        raise UnsupportedContractError(
            "The app SDK needs a server in the OpenRPC contract"
        )
    files = render_files(
        ir,
        TypeScriptClientOptions(
            client_name="RpcClient",
            with_transport="websocket",
            bindings=tuple(map(load_binding, bindings)),
            contract=contract,
        ),
        shared_models=SharedModels(module=MODELS, names=types.models.rpc_names()),
    )
    files["problem.ts"] = 'export * from "../problem.js";\n'
    include_runtime(result, "rpc", files)
    if any(v.name == "baseUrl" for v in connect_variables(ir)):
        result.flags.add("rpcBase")
    if ir.sockets:
        result.flags.add("sockets")
    if ir.binary_streams:
        result.flags.add("binary")
    for op in chain[RouteDecl | NotificationDecl | BinaryStreamDecl | SocketDecl](
        ir.operations, ir.notifications, ir.binary_streams, ir.sockets
    ):
        path = tuple(map(typescript_identifier, (*op.path, op.operation_name)))
        member = ".".join(path)
        imports: set[str] = set()
        if isinstance(op, RouteDecl) or (
            isinstance(op, NotificationDecl) and op.subscription
        ):
            signature = rpc_method_signature(op, model_name=lambda name: f"M.{name}")
            if isinstance(op, RouteDecl):
                imports.add("RpcRequestOptions")
                payload = op.result
            else:
                imports.add("RpcStream")
                payload = op.payload
            if signature.params is not None or named_types(payload):
                imports.add("models")
            arguments = tuple(Argument(text=p) for p in signature.parameters)
            returns = signature.returns
            passed = ", ".join(signature.arguments)
        else:
            imports.add("rpc")
            method = "RpcClient" + "".join(f'["{part}"]' for part in path)
            returns = f"ReturnType<{method}>"
            arguments = (Argument(text=f"...args: Parameters<{method}>"),)
            passed = "...args"
        body = call(
            "return this.rpc().then", [f"(c) => c.{member}({passed})"], BODY_INDENT
        )
        if isinstance(op, NotificationDecl) and not op.subscription:
            result.flags.add("notifications")
            imports.add("observe")
            arguments = (Argument(text="options?: { signal?: AbortSignal }"),)
            body = call(
                "return observe",
                [f"() => this.rpc().then((c) => c.{member}())", SIGNAL],
                BODY_INDENT,
            )
        session = op.session if isinstance(op, RouteDecl | NotificationDecl) else None
        result.operations.append(
            SdkOperation(
                path=path if len(path) > 1 else ("rpc", *path),
                source="rpc:" + op.rpc_name,
                session=None
                if session is None
                else tuple(map(typescript_identifier, session.split("."))),
                arguments=arguments,
                returns=returns,
                body=(body,),
                imports=frozenset(imports),
                doc=operation_doc(
                    op.summary,
                    "" if isinstance(op, NotificationDecl) else op.description,
                    f"RPC {op.rpc_name}",
                ),
            )
        )
