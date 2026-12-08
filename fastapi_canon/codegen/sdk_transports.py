import json
from itertools import chain
from typing import Any
from urllib.parse import unquote

from fastapi_canon.codegen.http_contract import SdkOperation, operation_doc
from fastapi_canon.codegen.schema_emitter import SharedModels
from fastapi_canon.codegen.typescript_schema import SchemaTypes
from fastapi_canon.integrations.sse.codegen.names import identifier
from fastapi_canon.integrations.sse.codegen.openapi import is_event_stream

# Transport clients live two directories below the package's model module.
_MODELS = "../../models.js"


class Transports:
    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.operations: list[SdkOperation] = []
        self.flags: set[str] = set()

    def include(self, kind: str, files: dict[str, str]) -> None:
        self.flags.add(kind)
        self.files.update(
            {f"src/runtime/{kind}/{path}": content for path, content in files.items()}
        )


def render_transports(documents: dict[str, Any], types: SchemaTypes) -> Transports:
    result = Transports()
    if any(
        is_event_stream(name)
        for item in types.document.get("paths", {}).values()
        for op in types.resolve(item).values()
        if isinstance(op, dict)
        for status, response in op.get("responses", {}).items()
        if status.startswith("2")
        for name in types.resolve(response).get("content", {})
    ):
        _sse(result, types)
    if "openrpc" in documents:
        _rpc(result, documents["openrpc"], types)
    if "webrtc" in documents:
        _rtc(result, documents["webrtc"], types)
    return result


def _sse(result: Transports, types: SchemaTypes) -> None:
    from fastapi_canon.integrations.sse.codegen.ir import build_ir
    from fastapi_canon.integrations.sse.codegen.typescript import generate_typescript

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
        member = "ctx.sse." + ".".join(path)
        argument = ""
        passed = ""
        if op.parameters or op.body:
            required = any(p.required for p in op.parameters) or (
                op.body and op.body.required
            )
            argument = f"input: NonNullable<Parameters<typeof {member}>[0]>{'' if required else ' = {}'}, "
            passed = "input, "
        expr = f"({argument}options: StreamOptions = {{}}): ReturnType<typeof {member}> => {member}({passed}{{...options, signal: ctx.signal(options.signal)}})"
        result.operations.append(
            SdkOperation(
                path=path,
                source="sse:" + op.operation_id,
                expression=expr,
                imports=frozenset({"sse"}),
                doc=operation_doc(
                    op.summary,
                    op.description,
                    f"SSE {op.method.upper()} {op.path}",
                    deprecated=op.deprecated,
                ),
            )
        )


def _rpc(result: Transports, document: dict[str, Any], types: SchemaTypes) -> None:
    from fastapi_canon.integrations.websockets.codegen import (
        TypeScriptClientOptions,
        build_ir,
    )
    from fastapi_canon.integrations.websockets.codegen.ir import (
        BinaryStreamDecl,
        NotificationDecl,
        RouteDecl,
        SocketDecl,
        connect_variables,
    )
    from fastapi_canon.integrations.websockets.codegen.typescript import (
        render_files,
        typescript_identifier,
    )

    document = types.models.transport_document(document, rpc=True)
    ir = build_ir(document)
    if not (ir.operations or ir.notifications or ir.binary_streams or ir.sockets):
        return
    if not ir.servers:
        raise ValueError("The app SDK needs a server in the OpenRPC contract")
    files = render_files(
        ir,
        TypeScriptClientOptions(client_name="RpcClient", with_transport="websocket"),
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
        method = "RpcClient" + "".join(f'["{part}"]' for part in path)
        expr = f"(...args: Parameters<{method}>): ReturnType<{method}> => ctx.rpc().then(c => c.{member}(...args))"
        imports = {"rpc"}
        if isinstance(op, NotificationDecl) and not op.subscription:
            result.flags.add("notifications")
            imports.add("observe")
            expr = f"(options: {{signal?: AbortSignal}} = {{}}): ReturnType<{method}> => observe(() => ctx.rpc().then(c => c.{member}()), ctx.signal(options.signal))"
        result.operations.append(
            SdkOperation(
                path=path if len(path) > 1 else ("rpc", *path),
                source="rpc:" + op.rpc_name,
                expression=expr,
                imports=frozenset(imports),
                doc=operation_doc(
                    op.summary,
                    "" if isinstance(op, NotificationDecl) else op.description,
                    f"RPC {op.rpc_name}",
                ),
            )
        )


def _rtc(result: Transports, document: dict[str, Any], types: SchemaTypes) -> None:
    from fastapi_canon.integrations.webrtc.codegen.typescript import (
        generate_typescript,
        session_member,
        session_type_name,
    )

    files = generate_typescript(
        document,
        client_name="MediaClient",
        shared_models=SharedModels(module=_MODELS, names=types.models.names),
    )
    result.include("rtc", files)
    for session in document["sessions"]:
        raw = session["name"]
        member = session_member(raw)
        name = session_type_name(raw)
        path = (member, "connect")
        opts = f"Media.{name}ConnectOptions"
        args = ""
        passed = ""
        if parameters := session.get("parameters"):
            params = f"Media.{name}Parameters"
            required = any(p["in"] == "path" and p["required"] for p in parameters)
            args = f"input: {params}{'' if required else ' = {}'}, "
            passed = "...input, "
            opts = f"Omit<{opts}, keyof {params}>"
        descriptor = {
            "path": session["path"],
            "parameters": [
                {"key": p["name"], "name": p["name"], "in": "path", "required": True}
                for p in parameters or ()
                if p["in"] == "path"
            ],
        }
        values = "input" if parameters else "{}"
        expr = f"({args}options: {opts} = {{}}): Promise<Media.{name}Session> => {{ const signal = ctx.signal(options.signal); return ctx.media({json.dumps(descriptor)}, {values}, signal).{member}.connect({{...options, {passed}signal}}); }}"
        result.operations.append(
            SdkOperation(
                path=path,
                source="rtc:" + raw,
                expression=expr,
                imports=frozenset({"rtc"}),
                doc=operation_doc(
                    session.get("description"), f"WebRTC {session['path']}"
                ),
            )
        )
