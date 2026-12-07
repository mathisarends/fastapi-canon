from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from importlib import resources
from typing import Any

from fastapi_canon.codegen.schema_emitter import (
    SchemaEmitter,
    property_name,
    schema_description,
    typescript_doc,
)
from fastapi_canon.integrations.webrtc.protocol import PROTOCOL_VERSION, SUBPROTOCOL

_CONTRACT_VERSION = 1
DEFAULT_CLIENT_NAME = "RtcClient"

_IDENTIFIER = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_RESERVED_WORDS = frozenset(
    [
        "break",
        "case",
        "catch",
        "class",
        "const",
        "continue",
        "debugger",
        "default",
        "delete",
        "do",
        "else",
        "enum",
        "export",
        "extends",
        "false",
        "finally",
        "for",
        "function",
        "if",
        "import",
        "in",
        "instanceof",
        "new",
        "null",
        "return",
        "super",
        "switch",
        "this",
        "throw",
        "true",
        "try",
        "typeof",
        "var",
        "void",
        "while",
        "with",
        "as",
        "implements",
        "interface",
        "let",
        "package",
        "private",
        "protected",
        "public",
        "static",
        "yield",
        "any",
        "boolean",
        "number",
        "string",
        "symbol",
        "type",
        "unknown",
        "never",
        "object",
        "bigint",
        "undefined",
        "await",
        "async",
        "constructor",
    ]
)
# Option names consumed by the runtime; parameters cannot reuse them.
_RESERVED_OPTIONS = frozenset(
    {
        "tracks",
        "signal",
        "timeoutMs",
        "query",
        "rtcConfiguration",
        "sendBufferHighBytes",
        "sendTimeoutMs",
        "onTrack",
        "onMessage",
        "onStateChange",
        "onError",
        "onClose",
    }
)
_EXPORTED = re.compile(
    r"^export (?:abstract )?(?:class|function|async function|const|type|interface)"
    r" (\w+)",
    re.MULTILINE,
)


class ContractError(ValueError):
    """The contract cannot be turned into a client."""


def generate_typescript(
    contract: Mapping[str, Any],
    *,
    client_name: str = DEFAULT_CLIENT_NAME,
    header: str = "",
    model_exports: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return the generated files, keyed by their relative path."""
    _check_contract(contract)
    if not _IDENTIFIER.fullmatch(client_name) or client_name in _RESERVED_WORDS:
        raise ContractError(f"--client-name {client_name!r} is not a TS identifier")
    runtime = runtime_source()
    sessions: list[Mapping[str, Any]] = list(contract["sessions"])
    names_in_use = {name: "the runtime" for name in _EXPORTED.findall(runtime)}
    names_in_use["models"] = "the models import"

    def claim(registry: dict[str, str], name: str, owner: str) -> None:
        previous = registry.get(name)
        if previous is not None:
            raise ContractError(
                f"Generated name {name!r} for {owner} clashes with {previous}; "
                "rename the session or pass another --client-name"
            )
        registry[name] = owner

    claim(names_in_use, client_name, "the client class")
    members = {"config": "the client configuration member"}
    for session in sessions:
        pascal = session_type_name(session["name"])
        owner = f"session {session['name']!r}"
        claim(members, session_member(session["name"]), owner)
        for name in (
            f"{pascal}Channels",
            f"{pascal}Parameters",
            f"{pascal}ConnectOptions",
            f"{pascal}Session",
            f"{session_member(session['name'])}Descriptor",
        ):
            claim(names_in_use, name, owner)
    names = _definition_names(contract.get("definitions", {}), set(names_in_use))
    emitter = SchemaEmitter(names, error=ContractError)
    if model_exports is None:
        models = _models(contract.get("definitions", {}), emitter)
    else:
        models = (
            "".join(
                f'export type {local} = import("../../models.js").'
                f"{model_exports[raw]};\n"
                for raw, local in names.items()
            )
            or "export {};\n"
        )

    banner = _banner(header)
    return {
        "runtime.ts": runtime,
        "models.ts": banner + models,
        "client.ts": banner
        + _client(sessions, client_name, emitter, wire_names=model_exports is not None),
        "index.ts": banner
        + 'export * from "./runtime.js";\n'
        + 'export * from "./models.js";\n'
        + 'export * from "./client.js";\n',
    }


# Supported generator runtime-resource accessor; callers may be external.
def runtime_source() -> str:  # smelt: ignore[VIS009] -- external API
    """Return the static TypeScript runtime shipped with the package."""
    return (
        resources.files("fastapi_canon.integrations.webrtc.codegen")
        .joinpath("templates/runtime.ts")
        .read_text(encoding="utf-8")
    )


def session_member(name: str) -> str:
    pascal = session_type_name(name).lstrip("_")
    result = pascal[:1].lower() + pascal[1:]
    if not result or result[0].isdigit() or result in _RESERVED_WORDS:
        return f"_{result}"
    return result


def session_type_name(name: str) -> str:
    result = "".join(word[:1].upper() + word[1:] for word in _words(name)) or "Session"
    return f"_{result}" if result[0].isdigit() else result


# ------------------------------------------------------------------ client

_RECEIVE_TYPES = {
    "raw": "string | ArrayBuffer",
    "text": "string",
    "binary": "ArrayBuffer",
    "none": "never",
}
_SEND_TYPES = {
    "raw": "string | ArrayBuffer | ArrayBufferView",
    "text": "string",
    "binary": "ArrayBuffer | ArrayBufferView",
    "none": "never",
}


def _check_contract(contract: Mapping[str, Any]) -> None:
    if not isinstance(contract, Mapping):
        raise ContractError("The contract must be a JSON object")
    if contract.get("contract_version") != _CONTRACT_VERSION:
        raise ContractError(
            f"Unsupported contract version {contract.get('contract_version')!r}; "
            f"this generator reads version {_CONTRACT_VERSION}"
        )
    if (
        contract.get("protocol") != PROTOCOL_VERSION
        or contract.get("subprotocol") != SUBPROTOCOL
    ):
        raise ContractError(
            f"The contract uses protocol {contract.get('subprotocol')!r}; the "
            f"runtime speaks {SUBPROTOCOL!r}"
        )
    if not isinstance(contract.get("sessions"), list):
        raise ContractError("The contract has no session list")


def _banner(header: str) -> str:
    lines = ["// Generated by fastapi-canon; do not edit. Regenerate the client."]
    if header:
        lines.append(f"// {header}")
    return "\n".join(lines) + "\n\n"


# ------------------------------------------------------------------ models


def _definition_names(
    definitions: Mapping[str, Any], taken: set[str]
) -> dict[str, str]:
    names: dict[str, str] = {}
    used = set(taken)
    for name in sorted(definitions):
        base = re.sub(r"[^A-Za-z0-9_$]", "_", name).strip("_") or "Model"
        if base[0].isdigit():
            base = f"_{base}"
        candidate = base
        if candidate in used or candidate in _RESERVED_WORDS:
            candidate = f"{base}Model"
        index = 2
        while candidate in used or candidate in _RESERVED_WORDS:
            candidate = f"{base}Model{index}"
            index += 1
        used.add(candidate)
        names[name] = candidate
    return names


def _models(definitions: Mapping[str, Any], emitter: SchemaEmitter) -> str:
    if not definitions:
        return "export {};\n"
    blocks: list[str] = []
    for name in sorted(definitions):
        schema = definitions[name]
        identifier = emitter.names[name]
        doc = typescript_doc(schema_description(schema), "")
        if _is_plain_object(schema):
            body = emitter.object_body(schema, "")
            blocks.append(f"{doc}export interface {identifier} {body}\n")
        else:
            blocks.append(f"{doc}export type {identifier} = {emitter.type(schema)};\n")
    return "\n".join(blocks)


def _is_plain_object(schema: Any) -> bool:
    return (
        isinstance(schema, Mapping)
        and schema.get("type") == "object"
        and "properties" in schema
        and not any(key in schema for key in ("anyOf", "oneOf", "allOf", "$ref"))
    )


def _client(
    sessions: Sequence[Mapping[str, Any]],
    client_name: str,
    emitter: SchemaEmitter,
    *,
    wire_names: bool,
) -> str:
    models = emitter.scoped("models.")
    runtime_types = [
        "ClientConfig",
        "ConnectOptions",
        "RtcSession",
        "SessionApi",
        "SessionDescriptor",
    ]
    out = [
        'import type * as models from "./models.js";\n' if emitter.names else "",
        "import {\n"
        + "".join(f"  type {name},\n" for name in runtime_types)
        + "  sessionApi,\n"
        + '} from "./runtime.js";\n',
    ]
    for session in sessions:
        out.append("\n" + _session_types(session, models, wire_names=wire_names))
    out.append(_client_class(sessions, client_name))
    return "".join(out)


def _session_types(
    session: Mapping[str, Any], models: SchemaEmitter, *, wire_names: bool
) -> str:
    name: str = session["name"]
    pascal = session_type_name(name)
    camel = session_member(name)
    parts: list[str] = []

    channels: Sequence[Mapping[str, Any]] = session["channels"]
    parts.append(
        f"/** Data channels of the `{name}` session, from the client's point of "
        "view. */\n"
    )
    if channels:
        lines = [f"export type {pascal}Channels = {{"]
        for channel in channels:
            send = _message_type(
                channel["receive_format"],
                channel.get("receive_schema"),
                _SEND_TYPES,
                models=models,
            )
            receive = _message_type(
                channel["send_format"],
                channel.get("send_schema"),
                _RECEIVE_TYPES,
                models=models,
            )
            lines.append(
                f"  readonly {property_name(channel['name'])}: {{\n"
                f"    readonly send: {send};\n"
                f"    readonly receive: {receive};\n"
                "  };"
            )
        lines.append("};\n")
        parts.append("\n".join(lines))
    else:
        parts.append(f"export type {pascal}Channels = Record<never, never>;\n")

    parameters = _parameters(session, wire_names=wire_names)
    options = f"ConnectOptions<{pascal}Channels>"
    if parameters:
        lines = [
            f"\n/** Path and query parameters of the `{name}` session. */",
            f"export type {pascal}Parameters = {{",
        ]
        for key, parameter in parameters:
            # Query requirements apply after shared credentials and per-call
            # query values are merged. Path parameters always stay local.
            optional = (
                "" if parameter["required"] and parameter["in"] == "path" else "?"
            )
            lines.append(
                typescript_doc(
                    schema_description(parameter.get("schema")), "  "
                ).rstrip("\n")
            )
            value = models.type(parameter.get("schema"), "  ")
            lines.append(f"  readonly {property_name(key)}{optional}: {value};")
        lines.append("};\n")
        parts.append("\n".join(line for line in lines if line))
        options = f"{options} & {pascal}Parameters"
    parts.append(f"\nexport type {pascal}ConnectOptions = {options};\n")
    parts.append(f"export type {pascal}Session = RtcSession<{pascal}Channels>;\n")

    descriptor = {
        "name": name,
        "path": session["path"],
        "role": session["role"],
        "media": {
            "audio": session["media"]["audio"],
            "video": session["media"]["video"],
        },
        "channels": [
            {
                "name": channel["name"],
                "receiveFormat": channel["receive_format"],
                "sendFormat": channel["send_format"],
            }
            for channel in channels
        ],
        "parameters": [
            {
                "name": parameter["name"],
                "key": key,
                "in": parameter["in"],
                "required": parameter["required"],
            }
            for key, parameter in parameters
        ],
    }
    if "admission_errors" in session:
        descriptor["admissionErrors"] = session["admission_errors"]
    parts.append(
        f"\nexport const {camel}Descriptor: SessionDescriptor = "
        f"{_ts_value(descriptor, '')};\n"
    )
    return "".join(parts)


def _message_type(
    message_format: str,
    schema: Any,
    fallback: Mapping[str, str],
    *,
    models: SchemaEmitter,
) -> str:
    if message_format == "json":
        return models.type(schema, "    ")
    try:
        return fallback[message_format]
    except KeyError:
        raise ContractError(f"Unknown message format {message_format!r}") from None


def _parameters(
    session: Mapping[str, Any], *, wire_names: bool
) -> list[tuple[str, Mapping[str, Any]]]:
    result: list[tuple[str, Mapping[str, Any]]] = []
    keys: dict[str, str] = {}
    for parameter in session.get("parameters", []):
        if parameter.get("in") not in ("path", "query"):
            raise ContractError(f"Unsupported parameter location {parameter!r}")
        key = parameter["name"] if wire_names else session_member(parameter["name"])
        if key in _RESERVED_OPTIONS:
            raise ContractError(
                f"Parameter {parameter['name']!r} of session {session['name']!r} "
                f"collides with the connect option {key!r}; give it an alias"
            )
        if key in keys:
            raise ContractError(
                f"Parameters {keys[key]!r} and {parameter['name']!r} of session "
                f"{session['name']!r} both map to {key!r}"
            )
        keys[key] = parameter["name"]
        result.append((key, parameter))
    return result


def _client_class(sessions: Sequence[Mapping[str, Any]], client_name: str) -> str:
    lines = [
        "",
        "/** Typed WebRTC sessions of the application. */",
        f"export class {client_name} {{",
    ]
    for session in sessions:
        pascal = session_type_name(session["name"])
        doc = typescript_doc(session.get("description"), "  ")
        if doc:
            lines.append(doc.rstrip("\n"))
        lines.append(
            f"  readonly {session_member(session['name'])}: "
            f"SessionApi<{pascal}Channels, {pascal}ConnectOptions>;"
        )
    if sessions:
        lines.append("")
    lines.append("  constructor(readonly config: ClientConfig = {}) {")
    for session in sessions:
        pascal = session_type_name(session["name"])
        camel = session_member(session["name"])
        lines.append(
            f"    this.{camel} = sessionApi<{pascal}Channels, {pascal}ConnectOptions>"
            f"(config, {camel}Descriptor);"
        )
    lines.append("  }")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _ts_value(value: Any, indent: str) -> str:
    inner = indent + "  "
    if isinstance(value, Mapping):
        if not value:
            return "{}"
        items = [
            f"{inner}{property_name(k)}: {_ts_value(v, inner)},"
            for k, v in value.items()
        ]
        return "{\n" + "\n".join(items) + f"\n{indent}}}"
    if isinstance(value, list):
        if not value:
            return "[]"
        items = [f"{inner}{_ts_value(v, inner)}," for v in value]
        return "[\n" + "\n".join(items) + f"\n{indent}]"
    return json.dumps(value, ensure_ascii=False)


def _words(name: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [word for word in re.split(r"[^A-Za-z0-9]+", spaced) if word]
