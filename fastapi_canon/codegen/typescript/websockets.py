from __future__ import annotations

from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi_canon.codegen.errors import UnsupportedContractError
from fastapi_canon.codegen.schema_emitter import SharedModels

from .layout import BODY_INDENT, Code, call
from .operations import Argument, SdkOperation, operation_doc
from .schema import SchemaTypes
from .transports import MODELS, SIGNAL, Transports, include_runtime

if TYPE_CHECKING:
    from fastapi_canon.websockets.codegen.ir import SocketDecl


def websocket_transport(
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
        named_error_codes,
        named_types,
    )
    from fastapi_canon.websockets.codegen.typescript import (
        call_signature,
        render_files,
        schema_name,
        typescript_identifier,
    )

    document = types.models.transport_document(document, websocket=True)
    ir = build_ir(document)
    if not (ir.operations or ir.notifications or ir.binary_streams or ir.sockets):
        return
    if not ir.connections and not ir.dedicated_only:
        raise UnsupportedContractError(
            "The app SDK needs a WebSocket connection in the OpenRPC contract"
        )
    result.websocket_errors = tuple(
        schema_name(code) + "Error" for code in named_error_codes(ir)
    )
    files = render_files(
        ir,
        TypeScriptClientOptions(
            client_name="WebSocketClient",
            bindings=tuple(map(load_binding, bindings)),
            contract=contract,
        ),
        shared_models=SharedModels(module=MODELS, names=types.models.websocket_names()),
    )
    files["problem.ts"] = 'export * from "../problem.js";\n'
    include_runtime(result, "websocket", files)
    if any(v.name == "baseUrl" for v in connect_variables(ir)):
        result.flags.add("websocketBase")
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
            signature = call_signature(op, model_name=lambda name: f"M.{name}")
            if isinstance(op, RouteDecl):
                imports.add("WebSocketRequestOptions")
                payload = op.result
            else:
                imports.add("WebSocketStream")
                payload = op.payload
            if signature.params is not None or named_types(payload):
                imports.add("models")
            *leading, options = signature.parameters
            arguments = (
                *(Argument(text=p) for p in leading),
                Argument(text=options, wrapped=signature.wrapped_options),
            )
            returns = signature.returns
            passed = ", ".join(signature.arguments)
        else:
            imports.add("websocket")
            method = _client_method(path)
            returns = f"ReturnType<{method}>"
            arguments = (Argument(text=f"...args: Parameters<{method}>"),)
            passed = "...args"
        body = call(
            "return this.websocket().then",
            [f"(c) => c.{member}({passed})"],
            BODY_INDENT,
        )
        if isinstance(op, NotificationDecl) and not op.subscription:
            result.flags.add("notifications")
            imports.add("observe")
            arguments = (Argument(text="options?: { signal?: AbortSignal }"),)
            body = call(
                "return observe",
                [f"() => this.websocket().then((c) => c.{member}())", SIGNAL],
                BODY_INDENT,
            )
        session = connection = None
        if isinstance(op, RouteDecl | NotificationDecl) and op.session:
            session, connection = op.session, op.connection
        result.operations.append(
            SdkOperation(
                path=path if len(path) > 1 else ("websocket", *path),
                source="websocket:" + op.wire_name,
                session=None
                if session is None
                else tuple(map(typescript_identifier, session.split("."))),
                connection=connection,
                arguments=arguments,
                returns=returns,
                body=(body,),
                imports=frozenset(imports),
                doc=operation_doc(
                    op.summary,
                    "" if isinstance(op, NotificationDecl) else op.description,
                    f"WebSocket {op.wire_name}",
                ),
                url=_socket_url(op, path) if isinstance(op, SocketDecl) else None,
            )
        )


def _socket_url(op: SocketDecl, path: tuple[str, ...]) -> SdkOperation:
    from fastapi_canon.websockets.codegen.typescript import (
        input_value,
        typescript_identifier,
    )

    inputs = (*op.call_variables, *op.query)
    required = any(variable.required for variable in op.call_variables)
    required = required or any(item.required for item in op.query)
    optional = "" if required else "?"
    values: list[str | dict[str, Code]] = ["input"] if inputs else []
    if op.query:
        values = [
            {item.name: Code(text=input_value(item.name)) for item in group}
            for group in (op.call_variables, op.query)
        ]
    socket = f"sockets.{typescript_identifier(op.wire_name)}"
    return SdkOperation(
        path=path,
        source="websocket:" + op.wire_name,
        arguments=tuple(
            Argument(text=f"input{optional}: Parameters<{_client_method(path)}>[0]")
            for _ in inputs[:1]
        ),
        returns="string",
        body=(
            call("return Resource.socketUrl", ["this", socket, *values], BODY_INDENT),
        ),
        imports=frozenset({"sockets", *(["websocket"] if inputs else [])}),
        doc=f"URL of the WebSocket {op.wire_name}, for a connection you own",
    )


def _client_method(path: tuple[str, ...]) -> str:
    return "WebSocketClient" + "".join(f'["{part}"]' for part in path)
