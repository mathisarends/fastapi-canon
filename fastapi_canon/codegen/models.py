from collections.abc import Iterator, Mapping
from copy import deepcopy
from typing import Any
from urllib.parse import unquote

from pydantic import JsonValue

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.websockets.codegen import build_ir

from .errors import ClientNameError, UnsupportedContractError
from .identifiers import schema_name
from .problems import DEDICATED_ERRORS, WEBSOCKET_ERRORS


def websocket_types(*, dedicated_only: bool) -> tuple[str, ...]:
    return (
        "ClientTransport",
        "WebSocketClientCall",
        "WebSocketClientCallOutcome",
        "WebSocketClientMiddleware",
        "WebSocketConnectionState",
        "WebSocketStreamInfo",
        "WebSocketStreamOverflowHandler",
        *(("ConnectionName", "Endpoint") if not dedicated_only else ()),
    )


VIEWER_TYPES = (
    "ViewerOptions",
    "ViewerSession",
    "ViewerClose",
    "ViewerVideoStats",
    "MediaOptions",
    "WebRtcSession",
)
AUTH_TYPES = frozenset({"AuthContext", "ClientAuth"})
_RESERVED = frozenset(
    {
        *AUTH_TYPES,
        "Client",
        "ApiError",
        "ClientOptions",
        "AuthCredentials",
        "HttpError",
        "HttpOptions",
        "HttpTimeoutError",
        "Problem",
        "ProblemByCode",
        "ProblemCode",
        "ProblemError",
        "ProtocolError",
        "TransportError",
        *WEBSOCKET_ERRORS,
        *DEDICATED_ERRORS,
        "WebSocketConnectOptions",
        "WebSocketStreamValidationError",
        "BinaryStreamTimeoutError",
        "EventStreamError",
        "EventStreamParseError",
        "WebRtcError",
        "ValidationIssue",
        "IssueCode",
        "InputIssue",
        "ValidationProblem",
        "createClient",
        "problemFrom",
    }
)
_DEFAULT_NAMES = {"Problem": "HttpProblem"}
_ANNOTATIONS = frozenset(
    {
        "default",
        "deprecated",
        "description",
        "example",
        "examples",
        "title",
    }
)
_NAMED_SCHEMAS = frozenset({"$defs", "definitions", "patternProperties", "properties"})
_LITERALS = frozenset({"const", "enum"})
_MODEL_PREFIXES = {
    "openapi": "#/components/schemas/",
    "openrpc": "#/components/schemas/",
}


def require_discriminator_tags(  # noqa: C901 -- one branch per schema form
    documents: Mapping[str, Any],
) -> dict[str, dict[str, JsonValue]]:
    result = deepcopy(dict(documents))
    tags: dict[str, set[str]] = {}
    for kind, document in result.items():
        prefix = _MODEL_PREFIXES.get(kind)
        for node in _objects(document):
            discriminator = node.get("discriminator")
            if not isinstance(discriminator, dict):
                continue
            field = discriminator.get("propertyName")
            mapping = discriminator.get("mapping", {})
            if not isinstance(field, str) or not isinstance(mapping, dict):
                continue
            members = [
                *({"$ref": ref} for ref in mapping.values()),
                *node.get("oneOf", []),
                *node.get("anyOf", []),
            ]
            for member in members:
                ref = member.get("$ref") if isinstance(member, dict) else None
                if ref is None:
                    _require(member, field)
                elif prefix and isinstance(ref, str) and ref.startswith(prefix):
                    name = unquote(ref[len(prefix) :])
                    if "/" not in name:
                        name = name.replace("~1", "/").replace("~0", "~")
                        tags.setdefault(name, set()).add(field)
    for document in result.values():
        container = document.get("components", {}).get("schemas", {})
        for name, fields in tags.items():
            for field in fields:
                _require(container.get(name), field)
    return result


class SdkModels:
    def __init__(
        self, documents: Mapping[str, Any], aliases: Mapping[str, str]
    ) -> None:
        http = documents["openapi"].get("components", {}).get("schemas", {})
        websocket = _client_models(documents.get("openrpc", {}))
        self.schemas: dict[str, Any] = dict(http)
        self.embedded: dict[str, str] = {}
        self._merge_websocket(http, websocket)
        exported = _RESERVED
        if "openrpc" in documents:
            exported = exported.union(
                websocket_types(dedicated_only=not documents["openrpc"].get("servers")),
                {"WebSocketOptions", "WebSocketAdapter", "WebSocketRequestOptions"},
            )
        self.names = _model_names(self.schemas, aliases, exported)
        self.reserved = set(exported).union(self.names.values())

    def validate_typescript_client(self, name: str) -> None:
        reserved = self.reserved - {"Client"} | {
            "Root",
            "Promise",
            "AsyncDisposable",
            *VIEWER_TYPES,
        }
        if not _ascii_identifier(name) or not name[0].isupper() or name in reserved:
            raise ClientNameError(
                f"Invalid or reserved TypeScript SDK client-name: {name}"
            )

    def transport_document(
        self, document: dict[str, Any], *, websocket: bool = False
    ) -> dict[str, JsonValue]:
        schemas = document.get("components", {}).get("schemas", {})
        exported = {
            raw: self.names[self.websocket[raw] if websocket else raw]
            for raw in schemas
            if not websocket or raw in self.websocket
        }
        internal = schemas.keys() - exported.keys()
        for raw, name in exported.items():
            if name in internal:
                raise ClientNameError(
                    f"SDK model {raw!r} maps to internal OpenRPC schema {name!r}; "
                    "choose a different model-names alias"
                )
        if all(raw == name for raw, name in exported.items()):
            return document
        localized: dict[str, Any] = _references(
            document, "#/components/schemas/", exported
        )
        localized["components"]["schemas"] = {
            exported.get(raw, raw): schema
            for raw, schema in localized["components"]["schemas"].items()
        }
        return localized

    def websocket_names(self) -> dict[str, str]:
        return {
            (name := self.names[shared]): name for shared in self.websocket.values()
        }

    def _merge_websocket(
        self, http: Mapping[str, Any], websocket: Mapping[str, Any]
    ) -> None:
        for name, schema in http.items():
            base = name.removesuffix("Embedded")
            if base != name and base in http and _embedded_problem(http[base], schema):
                self.embedded[name] = base
        self.websocket = {name: name for name in websocket}
        for name in http.keys() & websocket.keys():
            if _same_shape(http[name], websocket[name]):
                continue
            if _closed_input(http[name], websocket[name]):
                variant = name + "Input"
                if variant in http or variant in websocket:
                    raise ClientNameError(
                        f"WebSocket input model collides at {variant}"
                    )
                self.websocket[name] = variant
            elif _embedded_problem(http[name], websocket[name]):
                variant = name + "Embedded"
                if variant in websocket or (
                    variant in http and self.embedded.get(variant) != name
                ):
                    raise ClientNameError(
                        f"Embedded WebSocket problem model collides at {variant}"
                    )
                self.websocket[name] = variant
                self.embedded[variant] = name
        for name, schema in websocket.items():
            self._add(
                self.websocket[name],
                _references(schema, "#/components/schemas/", self.websocket),
                "OpenRPC",
            )

    def _add(self, name: str, schema: Any, source: str) -> None:
        if name not in self.schemas:
            self.schemas[name] = schema
        elif not _same_shape(self.schemas[name], schema):
            raise UnsupportedContractError(
                f"Incompatible {source} definition for shared SDK model {name!r}: "
                f"OpenAPI #/components/schemas/{name} and {source} "
                f"#/components/schemas/{name}"
            )


def _model_names(
    schemas: Mapping[str, Any], aliases: Mapping[str, str], exported: frozenset[str]
) -> dict[str, str]:
    if not isinstance(aliases, Mapping) or aliases.keys() - schemas.keys():
        raise ConfigurationError(
            "model-names must map existing schema names to SDK names"
        )
    aliases = {**_DEFAULT_NAMES, **aliases}
    names = {raw: _type_name(raw, aliases) for raw in schemas}
    owners: dict[str, str] = {}
    for raw, name in sorted(names.items()):
        if isinstance(name, str) and name in owners:
            raise ClientNameError(
                f"SDK model collision at {name!r}: {owners[name]!r} and {raw!r}; "
                "set model-names"
            )
        if not _valid_model_name(name, alias=raw in aliases) or name in exported:
            raise ClientNameError(
                f"SDK model {raw!r} collides with an export or has an invalid "
                f"name {name!r}; set model-names to a unique PascalCase name"
            )
        owners[name] = raw
    return names


def _valid_model_name(name: object, *, alias: bool) -> bool:
    if not isinstance(name, str) or not _ascii_identifier(name):
        return False
    return not alias or name[0].isupper()


def _ascii_identifier(name: str) -> bool:
    return name.isascii() and name.isidentifier()


def _client_models(document: Mapping[str, Any]) -> dict[str, JsonValue]:
    schemas: dict[str, Any] = document.get("components", {}).get("schemas", {})
    if not schemas:
        return {}

    declared = {
        declaration.name for declaration in build_ir(dict(document)).declarations
    }
    return {name: schema for name, schema in schemas.items() if name in declared}


def _closed_input(http: Any, websocket: Any) -> bool:
    if not isinstance(http, dict) or not http.get("properties"):
        return False
    return "additionalProperties" not in http and _same_shape(
        {**http, "additionalProperties": False}, websocket
    )


def _embedded_problem(http: Any, websocket: Any) -> bool:
    if (
        not isinstance(http, dict)
        or not http.get("x-canon-problem")
        or not isinstance(websocket, dict)
    ):
        return False
    properties = dict(http.get("properties", {}))
    if properties.pop("status", None) is None:
        return False
    return _same_shape(
        {
            **http,
            "properties": properties,
            "required": [key for key in http.get("required", []) if key != "status"],
        },
        websocket,
    )


def _references(value: Any, prefix: str, names: Mapping[str, str]) -> Any:
    if isinstance(value, list):
        return [_references(item, prefix, names) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: _references(item, prefix, names) for key, item in value.items()}
    if isinstance(ref := value.get("$ref"), str) and ref.startswith(prefix):
        first, separator, rest = ref[len(prefix) :].partition("/")
        raw = unquote(first).replace("~1", "/").replace("~0", "~")
        wire = names.get(raw, raw).replace("~", "~0").replace("/", "~1")
        result["$ref"] = "#/components/schemas/" + wire + separator + rest
    return result


def _same_shape(left: Any, right: Any) -> bool:
    return bool(_shape(left) == _shape(right))


def _shape(schema: Any) -> Any:
    if isinstance(schema, list):
        return [_shape(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _ANNOTATIONS:
            continue
        if key in _NAMED_SCHEMAS and isinstance(value, dict):
            result[key] = {name: _shape(item) for name, item in value.items()}
        elif key == "required" and isinstance(value, list):
            result[key] = sorted(value)
        else:
            result[key] = value if key in _LITERALS else _shape(value)
    return result


# smelt: ignore[typing/untyped-dict-return] -- JSON Schema nodes
def _objects(value: Any) -> Iterator[dict[str, Any]]:
    pending = [value]
    while pending:
        match item := pending.pop():
            case dict():
                yield item
                pending.extend(item.values())
            case list():
                pending.extend(item)


def _require(schema: Any, field: str) -> None:
    if not isinstance(schema, dict) or field not in schema.get("properties", {}):
        return
    required = schema.get("required", [])
    if isinstance(required, list) and field not in required:
        schema["required"] = [*required, field]


def _type_name(raw: str, aliases: Mapping[str, str]) -> str:
    if raw in aliases:
        return aliases[raw]
    return schema_name(raw)
