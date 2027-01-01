import re
from typing import Any

from fastapi_canon.codegen.errors import ClientNameError
from fastapi_canon.codegen.features import Features, directory
from fastapi_canon.codegen.identifiers import typescript_identifier as identifier
from fastapi_canon.codegen.models import VIEWER_TYPES, SdkModels, websocket_types
from fastapi_canon.codegen.problems import websocket_errors
from fastapi_canon.codegen.writer import json_file
from fastapi_canon.errors import ConfigurationError

from .layout import WIDTH, literal
from .modules import import_lines
from .query import (
    MODULE as QUERY_MODULE,
    PEER as QUERY_PEER,
    PEER_RANGE as QUERY_PEER_RANGE,
)
from .transports import Transports


def index_module(  # noqa: C901, PLR0912 -- renders one file from top to bottom
    documents: dict[str, Any],
    transports: Transports,
    *,
    models: SdkModels,
    brands: set[str],
    client_name: str,
    problems: tuple[str, ...],
) -> str:
    if any(f"WebSocket{name}" == client_name for name in transports.websocket_errors):
        raise ClientNameError(
            f"WebSocket error collides with client-name: {client_name}"
        )
    exports = models.reserved | {client_name}
    runtime = exports - set(models.names.values())
    viewer_types = VIEWER_TYPES if "webrtc" in transports.flags else ()
    for name in (
        *sorted(brands),
        *viewer_types,
        *problems,
        *transports.stream_types,
        *(f"WebSocket{name}" for name in transports.websocket_errors),
    ):
        if name in exports:
            raise ClientNameError(
                f"Duplicate TypeScript SDK export: {name}. Set model-names or "
                "operation-names to avoid collisions"
            )
        exports.add(name)
        runtime.add(name)
    for name in transports.stream_enums:
        if name in runtime:
            raise ClientNameError(f"Duplicate TypeScript SDK export: {name}")
    websocket = "websocket" in transports.flags
    lines = [
        *import_lines(["createClient", f"type {client_name}"], "./client.ts", "export"),
        *import_lines(
            [
                "ClientOptions",
                *(
                    ["WebSocketOptions", "WebSocketAdapter", "WebSocketConnectOptions"]
                    if websocket
                    else []
                ),
            ],
            "./context.ts",
            "export type",
        ),
        *import_lines(
            ["ClientAuth", "AuthContext", "AuthCredentials"],
            "./transport/auth.ts",
            "export type",
        ),
        'export { problemFrom } from "./problems.ts";',
        *import_lines(["ProblemByCode"], "./problems.ts", "export type"),
        *import_lines(
            [
                "ApiError",
                "ProblemError",
                "ProtocolError",
                "TransportError",
                "type Problem",
                "type ValidationIssue",
            ],
            "./transport/problem.ts",
            "export",
        ),
    ]
    if "http" in transports.flags:
        lines.append('export type { HttpOptions } from "./transport/http.ts";')
    if transports.flags.intersection({"http", "sse"}):
        lines += import_lines(
            ["HttpError", "HttpTimeoutError", "isHttpError"],
            "./transport/http-errors.ts",
            "export",
        )
    if "sse" in transports.flags:
        lines += import_lines(
            ["EventStreamError", "EventStreamParseError"],
            "./transport/http-errors.ts",
            "export",
        )
    if websocket:
        lines += import_lines(
            [
                *websocket_types(dedicated_only="dedicated_only" in transports.flags),
                "WebSocketRequestOptions",
            ],
            "./transport/websocket/index.ts",
            "export type",
        )
        lines += import_lines(
            [
                *websocket_errors(transports.flags),
            ],
            "./transport/websocket/index.ts",
            "export",
        )
    if "webrtc" in transports.flags:
        lines += import_lines(
            ["WebRtcError", *(f"type {name}" for name in viewer_types)],
            "./transport/webrtc.ts",
            "export",
        )
    codes: dict[str, str] = {}
    for kind in ("openapi", "openrpc"):
        schemas = documents.get(kind, {}).get("components", {}).get("schemas", {})
        for schema in schemas.values():
            if (
                not isinstance(schema, dict)
                or schema.get("x-canon-problem") is not True
            ):
                continue
            props = schema.get("properties", {})
            code = props.get("code", {})
            uri = props.get("type", {})
            if not isinstance(code, dict) or not isinstance(uri, dict):
                continue
            code = code.get("const")
            if not isinstance(code, str) or not isinstance(uri.get("const"), str):
                continue
            name = identifier(code)
            if codes.setdefault(name, code) != code:
                raise ClientNameError(f"Problem codes collide at {name}")
    for session in documents.get("webrtc", {}).get("sessions", ()):
        for error in session.get("errors", ()):
            code = error["code"]
            name = identifier(code)
            if codes.setdefault(name, code) != code:
                raise ClientNameError(f"Problem codes collide at {name}")
    declaration = "export const problemCodes = "
    room = WIDTH - len(declaration + " as const;")
    codes = dict(sorted(codes.items()))
    lines.append(declaration + literal(codes, 0, room) + " as const;")
    return "\n".join(lines) + "\n"


def package_files(
    name: object, features: Features, *, bindings: bool, query: bool
) -> dict[str, str]:
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*", name)
        or len(name) > 214
    ):
        raise ConfigurationError(f"Invalid SDK package-name: {name!r}")
    exports: dict[str, Any] = {}
    for path in sorted(features.children):
        base = "./dist/" + directory(path) + "index"
        exports[("/".join((".", *path)))] = {
            "types": base + ".d.ts",
            "import": base + ".js",
        }
    if bindings:
        exports["./bindings/*"] = "./dist/transport/websocket/bindings/*.js"
    peers: dict[str, Any] = {}
    if query:
        exports[f"./{QUERY_MODULE}"] = {
            "types": f"./dist/{QUERY_MODULE}.d.ts",
            "import": f"./dist/{QUERY_MODULE}.js",
        }
        peers = {
            "peerDependencies": {QUERY_PEER: QUERY_PEER_RANGE},
            "peerDependenciesMeta": {QUERY_PEER: {"optional": True}},
        }
    return {
        "package.json": json_file(
            {
                "name": name,
                "version": "0.0.0",
                "private": True,
                "type": "module",
                "exports": exports,
                "scripts": {"build": "tsc -p tsconfig.json"},
                **peers,
                "devDependencies": {
                    "typescript": "~6.0.3",
                    **peers.get("peerDependencies", {}),
                },
            }
        ),
        "tsconfig.json": json_file(
            {
                "compilerOptions": {
                    "module": "NodeNext",
                    "rewriteRelativeImportExtensions": True,
                    "target": "ES2022",
                    "lib": ["ES2022", "DOM", "DOM.Iterable", "ESNext.Disposable"],
                    "strict": True,
                    "rootDir": "src",
                    "outDir": "dist",
                    "declaration": True,
                    "noEmitOnError": True,
                },
                "include": ["src/**/*.ts"],
            }
        ),
    }
