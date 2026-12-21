from itertools import chain
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from fastapi_canon.codegen.http_contract import (
    Argument,
    SdkOperation,
    input_argument,
    input_expression,
    operation_doc,
    path_expression,
)
from fastapi_canon.codegen.schema_emitter import SharedModels, property_name
from fastapi_canon.codegen.typescript_layout import BODY_INDENT, Code, call
from fastapi_canon.codegen.typescript_schema import SchemaTypes
from fastapi_canon.sse.codegen.names import identifier
from fastapi_canon.sse.codegen.openapi import is_event_stream

_MODELS = "../../models.js"
_SIGNAL = "this.signal(options?.signal)"


class Transports:
    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.operations: list[SdkOperation] = []
        self.flags: set[str] = set()

    def include(self, kind: str, files: dict[str, str]) -> None:
        self.flags.add(kind)
        for path, content in files.items():
            self.files[f"src/runtime/{kind}/{path}"] = content


def render_transports(
    documents: dict[str, Any],
    types: SchemaTypes,
    *,
    bindings: list[str],
    contract: Path,
) -> Transports:
    if not isinstance(bindings, list) or not all(
        isinstance(name, str) and name.strip() for name in bindings
    ):
        raise ValueError("bindings must be a list of socket binding references")
    if bindings and not documents.get("openrpc", {}).get("x-canon-sockets"):
        raise ValueError("Cannot configure bindings without sockets")
    result = Transports()
    if _declares_event_stream(types):
        _sse(result, types)
    if "openrpc" in documents:
        _rpc(result, documents["openrpc"], types, bindings=bindings, contract=contract)
    for session in documents.get("webrtc", {}).get("sessions", []):
        if any(
            session[kind] in {"sendonly", "sendrecv"} for kind in ("audio", "video")
        ):
            result.flags.add("webrtc")
            result.operations.append(_viewer(session, types))
    return result


def _viewer(session: dict[str, Any], types: SchemaTypes) -> SdkOperation:
    feature, name, path = session["feature"], session["name"], session["path"]
    inputs = [
        f"{property_name(key)}: {types.expression(schema, use='input')}"
        for key, schema in session["parameters"].items()
    ]
    required = bool(inputs)
    query = session["query"]
    for key, field in query.items():
        required |= field["required"]
        marker = "" if field["required"] else "?"
        annotation = types.expression(field["schema"], use="input")
        inputs.append(f"{property_name(key)}{marker}: {annotation}")
    arguments = (input_argument(inputs, required=required),) if inputs else ()
    target: dict[str, Any] = {
        "path": Code(text=path_expression(path)),
        "timeoutMs": session["connectionTimeoutMs"],
    }
    if query:
        target["query"] = {key: Code(text=input_expression(key)) for key in query}
    return SdkOperation(
        path=(identifier(feature), identifier(name)),
        source=f"webrtc:{feature}.{name}",
        arguments=(*arguments, Argument(text="options?: ViewerOptions")),
        returns="Promise<ViewerSession>",
        body=(call("return Resource.view", ["this", "options", target], BODY_INDENT),),
        imports=frozenset({"webrtc", "path"} if session["parameters"] else {"webrtc"}),
        doc=operation_doc(f"Receive media from {path}. This viewer never sends media."),
    )


def _declares_event_stream(types: SchemaTypes) -> bool:
    paths = types.document.get("paths", {}).values()
    operations = (
        operation for item in paths for operation in types.resolve(item).values()
    )
    return any(
        isinstance(operation, dict) and _event_response(types, operation)
        for operation in operations
    )


def _event_response(types: SchemaTypes, operation: dict[str, Any]) -> bool:
    return any(
        is_event_stream(name)
        for status, response in operation.get("responses", {}).items()
        if status.startswith("2")
        for name in types.resolve(response).get("content", {})
    )


def _sse(result: Transports, types: SchemaTypes) -> None:
    from fastapi_canon.sse.codegen.ir import build_ir
    from fastapi_canon.sse.codegen.typescript import (
        generate_typescript,
        input_name,
    )

    names: dict[str, str] = {}
    document = types.models.transport_document(types.document)
    ir = build_ir(document, target="typescript", component_names=names, wire_names=True)
    exports = {
        local: unquote(ref.split("/", 3)[-1]).replace("~1", "/").replace("~0", "~")
        for ref, local in names.items()
        if len(unquote(ref).split("/")) == 4
    }
    files = generate_typescript(
        ir, shared_models=SharedModels(module=_MODELS, names=exports)
    )
    files["transport/errors.ts"] = 'export * from "../../http-errors.js";\n'
    files["transport/problem.ts"] = 'export * from "../../problem.js";\n'
    result.include("sse", files)
    for op in ir.operations:
        path = (*map(identifier, op.group), op.name)
        arguments = []
        if op.parameters or op.body:
            required = any(p.required for p in op.parameters) or (
                op.body and op.body.required
            )
            default = "" if required else " = {}"
            arguments.append(Argument(text=f"input: Sse.{input_name(op)}{default}"))
        options = {Code(text="...options"): None, "signal": Code(text=_SIGNAL)}
        stream = "return this.sse." + ".".join(path)
        result.operations.append(
            SdkOperation(
                path=path,
                source="sse:" + op.operation_id,
                arguments=(*arguments, Argument(text="options?: Sse.RequestOptions")),
                returns="",
                body=(
                    call(stream, [*("input" for _ in arguments), options], BODY_INDENT),
                ),
                imports=frozenset({"sse"}),
                doc=operation_doc(
                    op.summary,
                    op.description,
                    f"SSE {op.method.upper()} {op.path}",
                    deprecated=op.deprecated,
                ),
            )
        )


def _rpc(
    result: Transports,
    document: dict[str, Any],
    types: SchemaTypes,
    *,
    bindings: list[str],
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
        raise ValueError("The app SDK needs a server in the OpenRPC contract")
    files = render_files(
        ir,
        TypeScriptClientOptions(
            client_name="RpcClient",
            with_transport="websocket",
            bindings=tuple(load_binding(name) for name in bindings),
            contract=contract,
        ),
        shared_models=SharedModels(module=_MODELS, names=types.models.rpc_names()),
    )
    files["problem.ts"] = 'export * from "../problem.js";\n'
    result.include("rpc", files)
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
                [f"() => this.rpc().then((c) => c.{member}())", _SIGNAL],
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
