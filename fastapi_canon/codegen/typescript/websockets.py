from __future__ import annotations

import warnings
from collections.abc import Iterable, Iterator
from copy import deepcopy
from itertools import chain
from pathlib import Path
from typing import Any

from pydantic import JsonValue

from fastapi_canon.codegen import (
    ClientNameError,
    SharedModels,
    UnsupportedContractError,
    schema_name,
    typescript_identifier,
)
from fastapi_canon.openapi import BrandWarning
from fastapi_canon.websockets.codegen import TypeScriptClientOptions, build_ir
from fastapi_canon.websockets.codegen.ir import (
    BinaryStreamDecl,
    ClientIr,
    MessageStreamDecl,
    RouteDecl,
    SocketDecl,
    connect_variables,
    named_error_codes,
    named_types,
)
from fastapi_canon.websockets.codegen.options import load_binding
from fastapi_canon.websockets.codegen.typescript import (
    call_signature,
    input_value,
    render_files,
    ts_type,
)

from .layout import BODY_INDENT, Code, call
from .operations import Argument, SdkOperation, operation_doc
from .schema import SchemaTypes
from .transports import MODELS, Transports, include_runtime


def websocket_transport(  # noqa: C901, PLR0912 -- renders one file from top to bottom
    result: Transports,
    document: dict[str, Any],
    types: SchemaTypes,
    *,
    bindings: tuple[str, ...],
    contract: Path,
) -> None:

    ir, shared = _websocket_ir(document, types)
    if ir.empty:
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
        shared_models=shared,
    )
    include_runtime(result, "websocket", files)
    if any(v.name == "baseUrl" for v in connect_variables(ir)):
        result.flags.add("websocketBase")
    if ir.dedicated_only:
        result.flags.add("dedicated_only")
    if ir.sockets:
        result.flags.add("sockets")
    if ir.binary_streams:
        result.flags.add("binary")
    connections = {item.name: item.call_variables for item in ir.connections}
    for op in chain[RouteDecl | MessageStreamDecl | BinaryStreamDecl | SocketDecl](
        ir.operations, ir.message_streams, ir.binary_streams, ir.sockets
    ):
        path = tuple(map(typescript_identifier, (*op.path, op.operation_name)))
        member = ".".join(path)
        imports: set[str] = set()
        if isinstance(op, RouteDecl | MessageStreamDecl):
            signature = call_signature(op, model_name=_model)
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
            "return Resource.context(this).websocket().then",
            [f"(c) => c.{member}({passed})"],
            BODY_INDENT,
        )
        session = connection = None
        if isinstance(op, RouteDecl | MessageStreamDecl) and op.session:
            session, connection = op.session, op.connection
        variables = connections.get(connection or "", ())
        if any(named_types(variable.type) for variable in variables):
            imports.add("models")
        path_variables = {
            variable.name: ts_type(variable.type, _model) for variable in variables
        }
        session_path = (
            None
            if session is None
            else tuple(map(typescript_identifier, session.split(".")))
        )
        result.operations.append(
            SdkOperation(
                path=path,
                source="websocket:" + op.wire_name,
                session=session_path,
                connection=connection,
                path_variables=path_variables,
                arguments=arguments,
                returns=returns,
                body=(body,),
                imports=frozenset(imports),
                doc=operation_doc(
                    op.summary,
                    "" if isinstance(op, MessageStreamDecl) else op.description,
                    f"WebSocket {op.wire_name}",
                ),
                url=_socket_url(op, path) if isinstance(op, SocketDecl) else None,
            )
        )


def _websocket_ir(
    document: dict[str, Any], types: SchemaTypes
) -> tuple[ClientIr, SharedModels]:
    document = deepcopy(types.models.transport_document(document, websocket=True))
    names = types.models.websocket_names()
    schemas = document.setdefault("components", {}).setdefault("schemas", {})
    aliases: dict[str, JsonValue] = {}
    for node in _inline_brands(_inline_schemas(document)):
        name = types.brand(node)
        if (
            name in types.models.reserved
            or name in schemas
            or schema_name(name) in {"Promise", "AbortSignal", "Record"}
        ):
            raise ClientNameError(f"Duplicate TypeScript SDK export: {name}")
        aliases[name] = node["type"]
        node["$ref"] = f"#/components/schemas/{name}"
    for name, kind in aliases.items():
        schemas[name] = {"type": kind}
        names[name] = name
    return build_ir(document), SharedModels(module=MODELS, names=names)


def _inline_schemas(document: dict[str, Any]) -> Iterator[JsonValue]:
    for method in document.get("methods", ()):
        yield method["result"]["schema"]
    for stream in document.get("x-canon-streams", ()):
        yield stream["payload"]
    for group in ("servers", "x-canon-sockets", "x-canon-binary-streams"):
        for endpoint in document.get(group, ()):
            yield from endpoint.get("messages", {}).values()
            for key in ("variables", "query"):
                for item in endpoint.get(key, {}).values():
                    yield item.get("schema")


def _inline_brands(schemas: Iterable[Any]) -> Iterator[dict[str, JsonValue]]:
    for node in schemas:
        if not isinstance(node, dict):
            continue
        if "x-canon-brand" in node:
            yield node
            continue
        yield from _inline_brands((node.get("items"), node.get("additionalProperties")))
        yield from _inline_brands(node.get("anyOf", ()))
        yield from _inline_brands(node.get("oneOf", ()))
        for item in _inline_brands(node.get("prefixItems", ())):
            warnings.warn(
                f"Cannot preserve {item['x-canon-brand']} in inline WebSocket tuples. "
                "Declare a named type alias for the tuple.",
                BrandWarning,
                stacklevel=2,
            )


def _socket_url(op: SocketDecl, path: tuple[str, ...]) -> SdkOperation:

    inputs = (*op.call_variables, *op.query)
    required = any(variable.required for variable in op.call_variables)
    required = required or any(item.required for item in op.query)
    optional = "" if required else "?"
    values = [
        {item.name: Code(text=input_value(item.name)) for item in group}
        for group in (op.call_variables, op.query)
    ]
    while values and not values[-1]:
        values.pop()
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


def _model(name: str) -> str:
    return f"M.{name}"


def _client_method(path: tuple[str, ...]) -> str:
    return "WebSocketClient" + "".join(f'["{part}"]' for part in path)
