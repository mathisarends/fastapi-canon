import keyword
from collections.abc import Iterator, Mapping
from copy import deepcopy
from typing import Any
from urllib.parse import unquote

from pydantic import JsonValue

from fastapi_canon.integrations.sse.codegen.names import identifier

AUTH_TYPES = frozenset({"AuthContext", "ClientAuth"})
_RESERVED = frozenset(
    {
        *AUTH_TYPES,
        "Client",
        "ClientOptions",
        "AuthCredentials",
        "HttpError",
        "HttpOptions",
        "Problem",
        "ProblemError",
        "ProtocolError",
        "TransportError",
        "RpcClientError",
        "RpcConnectOptions",
        "createClient",
        "problemFrom",
        "problemCodes",
    }
)
_DEFAULT_NAMES = {"Problem": "HttpProblem"}
_PERMISSION_NAMES = "x-canon-permission-names"
_ANNOTATIONS = frozenset(
    {
        "default",
        "deprecated",
        "description",
        "example",
        "examples",
        "title",
        _PERMISSION_NAMES,
    }
)
_NAMED_SCHEMAS = frozenset({"$defs", "definitions", "patternProperties", "properties"})
_LITERALS = frozenset({"const", "enum"})
_MODEL_PREFIXES = {
    "openapi": "#/components/schemas/",
    "openrpc": "#/components/schemas/",
}


def require_discriminator_tags(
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
        rpc = _client_models(documents.get("openrpc", {}))
        self.schemas: dict[str, Any] = dict(http)
        self.embedded: dict[str, str] = {}
        self._merge_rpc(http, rpc)
        self.names = _model_names(self.schemas, aliases)
        self.reserved = set(_RESERVED).union(self.names.values())
        self.permission_enums = {
            self.names[raw]: _permission_members(raw, schema)
            for raw, schema in http.items()
            if isinstance(schema, dict) and _PERMISSION_NAMES in schema
        }

    def transport_document(
        self, document: dict[str, Any], *, rpc: bool = False
    ) -> dict[str, JsonValue]:
        schemas = document.get("components", {}).get("schemas", {})
        exported = {
            raw: self.names[self.rpc[raw] if rpc else raw]
            for raw in schemas
            if not rpc or raw in self.rpc
        }
        internal = schemas.keys() - exported.keys()
        for raw, name in exported.items():
            if name in internal:
                raise ValueError(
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

    def rpc_names(self) -> dict[str, str]:
        return {(name := self.names[shared]): name for shared in self.rpc.values()}

    def _merge_rpc(self, http: Mapping[str, Any], rpc: Mapping[str, Any]) -> None:
        for name, schema in http.items():
            base = name.removesuffix("Embedded")
            if base != name and base in http and _embedded_problem(http[base], schema):
                self.embedded[name] = base
        self.rpc = {name: name for name in rpc}
        for name in http.keys() & rpc.keys():
            if not _same_shape(http[name], rpc[name]) and _embedded_problem(
                http[name], rpc[name]
            ):
                variant = name + "Embedded"
                if variant in rpc or (
                    variant in http and self.embedded.get(variant) != name
                ):
                    raise ValueError(
                        f"Embedded RPC problem model collides at {variant}"
                    )
                self.rpc[name] = variant
                self.embedded[variant] = name
        for name, schema in rpc.items():
            self._add(
                self.rpc[name],
                _references(schema, "#/components/schemas/", self.rpc),
                "OpenRPC",
            )

    def _add(self, name: str, schema: Any, source: str) -> None:
        if name not in self.schemas:
            self.schemas[name] = schema
        elif not _same_shape(self.schemas[name], schema):
            raise ValueError(
                f"Incompatible {source} definition for shared SDK model {name!r}: "
                f"OpenAPI #/components/schemas/{name} and {source} #/components/schemas/{name}"
            )


def _permission_members(name: str, schema: Mapping[str, Any]) -> dict[str, str]:
    members = schema[_PERMISSION_NAMES]
    values = schema.get("enum")
    if (
        schema.get("type") != "string"
        or not isinstance(members, list)
        or not members
        or not isinstance(values, list)
        or len(members) != len(values)
        or not all(isinstance(value, str) for value in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError(f"Invalid permission enum {name!r}")
    result: dict[str, str] = {}
    for member, value in zip(members, values, strict=True):
        if (
            not isinstance(member, str)
            or not member.isascii()
            or not member.isidentifier()
            or keyword.iskeyword(member)
            or member.startswith("_")
            or member == "mro"
            or member in result
        ):
            raise ValueError(f"Invalid permission member {member!r} in {name!r}")
        result[member] = value
    return result


def _model_names(
    schemas: Mapping[str, Any], aliases: Mapping[str, str]
) -> dict[str, str]:
    if not isinstance(aliases, Mapping) or aliases.keys() - schemas.keys():
        raise ValueError("model-names must map existing schema names to SDK names")
    aliases = {**_DEFAULT_NAMES, **aliases}
    names = {raw: _type_name(raw, aliases) for raw in schemas}
    owners: dict[str, str] = {}
    for raw, name in sorted(names.items()):
        if isinstance(name, str) and name in owners:
            raise ValueError(
                f"SDK model collision at {name!r}: {owners[name]!r} and {raw!r}; set model-names"
            )
        if (
            not isinstance(name, str)
            or not name.isascii()
            or not name.isidentifier()
            or (raw in aliases and not name[0].isupper())
            or name in _RESERVED
        ):
            raise ValueError(
                f"SDK model {raw!r} collides with an export or has an invalid name {name!r}; set model-names to a unique PascalCase name"
            )
        owners[name] = raw
    return names


def _client_models(document: Mapping[str, Any]) -> dict[str, JsonValue]:
    schemas: dict[str, Any] = document.get("components", {}).get("schemas", {})
    if not schemas:
        return {}
    from fastapi_canon.integrations.websockets.codegen import build_ir

    declared = {
        declaration.name for declaration in build_ir(dict(document)).declarations
    }
    return {name: schema for name, schema in schemas.items() if name in declared}


def _embedded_problem(http: Any, rpc: Any) -> bool:
    if (
        not isinstance(http, dict)
        or not http.get("x-canon-problem")
        or not isinstance(rpc, dict)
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
        rpc,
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


# smelt: ignore-next[typing/untyped-dict-return] -- JSON Schema nodes
def _objects(value: Any) -> Iterator[dict[str, Any]]:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            yield item
            pending.extend(item.values())
        elif isinstance(item, list):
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
    return identifier(raw, upper=True)
