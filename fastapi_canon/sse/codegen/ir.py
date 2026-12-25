from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from fastapi_canon.codegen import operation_path, schema_name
from fastapi_canon.codegen import typescript_identifier as identifier

from .names import slug
from .openapi import (
    ContractError,
    Document,
    ParameterKey,
    is_event_stream,
    resolve_pointer,
    resolve_ref,
    validate_contract,
)

_REF_METADATA = {
    "title",
    "description",
    "default",
    "examples",
    "example",
    "deprecated",
    "readOnly",
    "writeOnly",
    "$comment",
    "externalDocs",
    "xml",
}

if TYPE_CHECKING:
    from fastapi_canon.codegen import ClientLanguage

    from .diagnostics import (
        GenerationDiagnostic,
    )


@dataclass(frozen=True, slots=True)
class Scalar:
    name: Literal[
        "string", "integer", "number", "boolean", "null", "never", "JsonValue"
    ]
    constraints: tuple[tuple[str, str | int | float], ...] = ()
    format: str | None = None


@dataclass(frozen=True, slots=True)
class LiteralType:
    value: str | int | float | bool | None


@dataclass(frozen=True, slots=True)
class EnumMember:
    name: str
    value: str


@dataclass(frozen=True, slots=True)
class StringEnum:
    members: tuple[EnumMember, ...]


@dataclass(frozen=True, slots=True)
class EnumAlias:
    target: str


@dataclass(frozen=True, slots=True)
class EnumValue:
    enum: str
    member: str


@dataclass(frozen=True, slots=True)
class Reference:
    name: str


@dataclass(frozen=True, slots=True)
class Array:
    item: Type


@dataclass(frozen=True, slots=True)
class Field:
    name: str
    type: Type
    required: bool
    default: LiteralType | None = None


@dataclass(frozen=True, slots=True)
class Object:
    fields: tuple[Field, ...]
    additional: Type | None = None
    additional_forbidden: bool = False


@dataclass(frozen=True, slots=True)
class Union:
    members: tuple[Type, ...]
    discriminator: str | None = None


@dataclass(frozen=True, slots=True)
class Intersection:
    members: tuple[Type, ...]


type Type = (
    Scalar
    | LiteralType
    | Reference
    | Array
    | Object
    | Union
    | Intersection
    | StringEnum
    | EnumAlias
    | EnumValue
)


@dataclass(frozen=True, slots=True)
class Declaration:
    name: str
    type: Type


@dataclass(frozen=True, slots=True)
class Parameter:
    name: str
    argument: str
    location: Literal["path", "query", "header"]
    type: Type
    required: bool
    explode: bool = True


@dataclass(frozen=True, slots=True)
class Body:
    type: Type
    required: bool
    media_type: str = "application/json"


@dataclass(frozen=True, slots=True)
class ErrorResponse:
    status: str
    type: Type
    media_type: str


@dataclass(frozen=True, slots=True)
class SecurityScheme:
    name: str
    kind: str
    location: str | None
    parameter: str | None


@dataclass(frozen=True, slots=True)
class Operation:
    operation_id: str
    name: str
    namespace: tuple[str, ...]
    directory: str
    path: str
    method: str
    parameters: tuple[Parameter, ...]
    body: Body | None
    event: Type
    response_status: str
    errors: tuple[ErrorResponse, ...]
    security: tuple[dict[str, list[str]], ...]
    summary: str = ""
    description: str = ""
    deprecated: bool = False
    canon_stream: bool = False
    problems: tuple[tuple[str, Type], ...] = ()
    http_problems: tuple[tuple[str, Type], ...] = ()


@dataclass(frozen=True, slots=True)
class Contract:
    operations: tuple[Operation, ...]
    declarations: tuple[Declaration, ...]
    security_schemes: tuple[SecurityScheme, ...]

    @property
    def enum_names(self) -> tuple[str, ...]:
        return tuple(
            item.name
            for item in self.declarations
            if isinstance(item.type, StringEnum | EnumAlias)
        )


def build_ir(
    document: Document,
    *,
    target: ClientLanguage = "python",
    diagnostics: list[GenerationDiagnostic] | None = None,
    include_operations: tuple[str, ...] | None = None,
    component_names: dict[str, str] | None = None,
) -> Contract:
    validate_contract(document)
    if include_operations is not None and (
        not include_operations
        or any(not name for name in include_operations)
        or len(set(include_operations)) != len(include_operations)
    ):
        raise ContractError(
            "include_operations must contain unique nonempty operation IDs"
        )
    types = OpenApiTypes(document)
    operations: list[Operation] = []
    ids: set[str] = set()
    public_names: set[str] = set()
    names: set[tuple[tuple[str, ...], str]] = set()
    namespaces: dict[tuple[str, ...], tuple[str, ...]] = {}
    directories: dict[tuple[str, ...], tuple[str, ...]] = {}
    paths: Document = document.get("paths", {})
    for path, raw_path in sorted(paths.items()):
        path_item = resolve_ref(document, raw_path)
        for method in (
            "get",
            "post",
            "put",
            "patch",
            "delete",
            "options",
            "head",
            "trace",
        ):
            if method not in path_item:
                continue
            raw: Document = path_item[method]
            responses: Document = raw.get("responses", {})
            streams: list[tuple[str, Document]] = []
            errors: list[ErrorResponse] = []
            for status, value in sorted(responses.items()):
                response = resolve_ref(document, value)
                content: Document = response.get("content", {})
                if status.startswith("2"):
                    streams.extend(
                        (status, entry)
                        for name, entry in content.items()
                        if is_event_stream(name)
                    )
            if not streams:
                continue
            operation_id: str = raw.get("operationId", "")
            if not operation_id or operation_id in ids:
                raise ContractError(
                    f"Missing or duplicate streaming operationId: {operation_id!r}"
                )
            ids.add(operation_id)
            if (
                include_operations is not None
                and operation_id not in include_operations
            ):
                continue
            if len(streams) != 1 or method not in {"get", "post"}:
                raise ContractError(
                    f"Expected one GET/POST SSE success response: {method} {path}"
                )
            status, media = streams[0]
            profile = raw.get("x-canon-stream")
            if profile is not None and not isinstance(profile, dict):
                raise ContractError("Invalid Canon event stream profile")
            envelope = resolve_ref(
                document,
                cast(Document, profile).get("businessItemSchema", {})
                if profile is not None
                else media.get("itemSchema", {}),
            )
            data = resolve_ref(document, envelope.get("properties", {}).get("data", {}))
            if (
                data.get("contentMediaType") != "application/json"
                or "contentSchema" not in data
                or data.get("type") != "string"
                or "data" not in envelope.get("required", [])
                or envelope.get("type") != "object"
            ):
                raise ContractError(
                    f"SSE data needs application/json contentSchema: {path}"
                )
            public_name = schema_name(operation_id)
            if public_name in public_names:
                raise ContractError(f"Operation identifier collision: {public_name}")
            public_names.add(public_name)
            *parents, member = operation_path(operation_id)
            namespace = tuple(parents)
            keys = tuple(identifier(part) for part in namespace)
            directory = "/".join(slug(part) for part in namespace)
            for depth in range(1, len(namespace) + 1):
                for registry, key in (
                    (namespaces, keys[:depth]),
                    (directories, directory.split("/")[:depth]),
                ):
                    if (
                        registry.setdefault(tuple(key), namespace[:depth])
                        != namespace[:depth]
                    ):
                        raise ContractError(
                            f"Client namespace collision: {'.'.join(namespace[:depth])}"
                        )
            name = identifier(member)
            if (keys, name) in names:
                raise ContractError(
                    f"Operation name collision: {'.'.join((*keys, name))}"
                )
            names.add((keys, name))
            merged: dict[ParameterKey, Document] = {}
            for value in [*path_item.get("parameters", []), *raw.get("parameters", [])]:
                param = resolve_ref(document, value)
                merged[ParameterKey(param["in"], param["name"])] = param
            params: list[Parameter] = []
            arguments: set[str] = set()
            for (location, param_name), param in sorted(merged.items()):
                if location not in {"path", "query", "header"}:
                    raise ContractError(f"Unsupported parameter location: {location}")
                if "content" in param:
                    raise ContractError("Parameters with content are not supported")
                style = "form" if location == "query" else "simple"
                if param.get("style", style) != style or param.get(
                    "allowReserved", False
                ):
                    raise ContractError(
                        f"Unsupported serialization for parameter {param_name}"
                    )
                param_type = types.parse(param.get("schema", {}))
                if not _parameter_type(param_type, types, arrays=location == "query"):
                    supported = "scalar/array" if location == "query" else "scalar"
                    raise ContractError(
                        f"Only {supported} {location} parameters are supported: "
                        f"{param_name}"
                    )
                argument = identifier(param_name)
                if argument in arguments:
                    raise ContractError(f"Parameter name collision: {argument}")
                arguments.add(argument)
                params.append(
                    Parameter(
                        param_name,
                        argument,
                        cast(Any, location),
                        param_type,
                        param.get("required", False),
                        param.get("explode", location == "query"),
                    )
                )
            expected = set(re.findall(r"\{([^{}]+)\}", path))
            actual = {param.name for param in params if param.location == "path"}
            if expected != actual:
                raise ContractError(
                    f"Path placeholders do not match parameters: {path}"
                )
            body: Body | None = None
            if "requestBody" in raw:
                request = resolve_ref(document, raw["requestBody"])
                content = request.get("content", {})
                if method != "post" or set(content) != {"application/json"}:
                    raise ContractError(
                        "Streaming request bodies must be POST application/json"
                    )
                if "body" in arguments:
                    raise ContractError(
                        "Parameter 'body' conflicts with the request body"
                    )
                body = Body(
                    types.parse(content["application/json"].get("schema", {})),
                    request.get("required", False),
                )
            http_problems: dict[str, Type] = {}
            for code, value in sorted(responses.items()):
                if code.startswith("2"):
                    continue
                content = resolve_ref(document, value).get("content", {})
                for media_type, error_media in sorted(content.items()):
                    if "schema" in error_media:
                        errors.append(
                            ErrorResponse(
                                code, types.parse(error_media["schema"]), media_type
                            )
                        )
                        for uri, payload in types.http_problems(
                            media_type, error_media["schema"]
                        ):
                            if http_problems.setdefault(uri, payload) != payload:
                                raise ContractError(
                                    f"Conflicting HTTP problem models for {uri}"
                                )
            problem_bindings: list[tuple[str, Type]] = []
            profile = raw.get("x-canon-stream")
            if profile is not None:
                if (
                    profile.get("version") != 1
                    or profile.get("problemEvent") != "canon.problem"
                    or profile.get("completeEvent") != "canon.complete"
                ):
                    raise ContractError("Unsupported Canon event stream profile")
                for problem in profile.get("problems", []):
                    schema = resolve_ref(document, problem)
                    type_uri = schema.get("properties", {}).get("type", {}).get("const")
                    if not isinstance(type_uri, str):
                        raise ContractError("Canon problems need a constant type URI")
                    problem_bindings.append((type_uri, types.parse(problem)))
            operations.append(
                Operation(
                    operation_id,
                    name,
                    namespace,
                    directory,
                    path,
                    method.upper(),
                    tuple(params),
                    body,
                    types.parse(data["contentSchema"]),
                    status,
                    tuple(errors),
                    tuple(raw.get("security", document.get("security", []))),
                    raw.get("summary", ""),
                    raw.get("description", ""),
                    raw.get("deprecated", False),
                    profile is not None,
                    tuple(problem_bindings),
                    tuple(http_problems.items()),
                )
            )
    for keys, name in names:
        if (*keys, name) in namespaces:
            raise ContractError(
                f"Operation and namespace share a name: {'.'.join((*keys, name))}"
            )
    if include_operations is not None and (missing := set(include_operations) - ids):
        raise ContractError(f"Unknown SSE operation IDs: {', '.join(sorted(missing))}")
    security: Document = document.get("components", {}).get("securitySchemes", {})
    resolved = {
        name: resolve_ref(document, value) for name, value in sorted(security.items())
    }
    schemes = tuple(
        SecurityScheme(name, scheme["type"], scheme.get("in"), scheme.get("name"))
        for name, scheme in resolved.items()
    )
    from .diagnostics import (
        collect_diagnostics,
        emit_diagnostics,
    )
    from .enums import with_enums

    contract = with_enums(Contract(tuple(operations), types.declarations(), schemes))
    if component_names is not None:
        component_names.update((ref, name) for name, ref in types.names.items())
    found = collect_diagnostics(document, contract, target)
    if diagnostics is None:
        emit_diagnostics(found)
    else:
        diagnostics.extend(found)
    return contract


class OpenApiTypes:
    def __init__(self, document: Document) -> None:
        self.document = document
        self.names: dict[str, str] = {}
        self.pending: dict[str, Document | bool] = {}

    def declarations(self) -> tuple[Declaration, ...]:
        result: dict[str, Declaration] = {}
        while todo := sorted(set(self.pending) - set(result)):
            for name in todo:
                result[name] = Declaration(name, self.parse(self.pending[name]))
        return tuple(result[name] for name in sorted(result))

    def http_problems(
        self, media_type: str, schema: Document | bool
    ) -> Iterator[tuple[str, Type]]:
        media = media_type.partition(";")[0].strip().lower()
        if media != "application/problem+json" or isinstance(schema, bool):
            return
        root = resolve_ref(self.document, schema)
        for variant in root.get("oneOf", root.get("anyOf", [schema])):
            if isinstance(variant, bool):
                continue
            shape = resolve_ref(self.document, variant)
            type_field = shape.get("properties", {}).get("type")
            if not isinstance(type_field, dict):
                continue
            uri = cast(Document, type_field).get("const")
            if isinstance(uri, str):
                yield uri, self.parse(variant)

    def parse(self, schema: Any) -> Type:
        if schema is True or schema == {}:
            return Scalar("JsonValue")
        if schema is False:
            return Scalar("never")
        if not isinstance(schema, dict):
            raise ContractError(f"Expected a Schema Object, got {schema!r}")
        node = cast(Document, schema)
        if "$ref" in node:
            ref: str = node["$ref"]
            if not ref.startswith("#/components/schemas/"):
                raise ContractError(
                    f"Type references must point to components/schemas: {ref}"
                )
            constraints = sorted(key for key in node if _ref_constraint(key))
            if constraints:
                raise ContractError(
                    f"Unsupported constraints alongside $ref {ref}: {constraints}. "
                    "Define a standalone schema containing the full restrictions."
                )
            target = resolve_pointer(self.document, ref)
            if isinstance(target, dict):
                resolve_ref(self.document, cast(Document, target))
            name = schema_name(
                ref.rsplit("/", 1)[-1].replace("~1", "/").replace("~0", "~")
            )
            if name == "JsonValue":
                if target == {} or target is True:
                    return Scalar("JsonValue")
                raise ContractError(f"{ref} collides with the SDK's built-in JsonValue")
            previous = self.names.get(name)
            if previous is not None and previous != ref:
                if previous.rsplit("/", 1)[-1] == ref.rsplit("/", 1)[-1] and json.dumps(
                    self.pending[name], sort_keys=True
                ) == json.dumps(target, sort_keys=True):
                    return Reference(name)
                raise ContractError(
                    f"Schema name collision for {name}: {previous} and {ref}"
                )
            self.names[name] = ref
            self.pending[name] = target
            return Reference(name)
        constraints = {
            "minLength": "min_length",
            "maxLength": "max_length",
            "pattern": "pattern",
            "minimum": "ge",
            "maximum": "le",
            "exclusiveMinimum": "gt",
            "exclusiveMaximum": "lt",
            "multipleOf": "multiple_of",
        }
        if set(node) & constraints.keys() and any(
            key in node for key in ("const", "enum", "oneOf", "anyOf", "allOf")
        ):
            raise ContractError(
                "Scalar constraints alongside enum/const or composition are not "
                "supported; put constraints on scalar branches instead"
            )
        if "const" in node:
            return _literal(node["const"])
        if "enum" in node:
            return Union(tuple(_literal(value) for value in node["enum"]))
        for keyword in ("oneOf", "anyOf", "allOf"):
            if keyword in node:
                members = tuple(self.parse(part) for part in node[keyword])
                if keyword == "allOf":
                    combined: Type = Intersection(members)
                else:
                    combined = Union(
                        members, node.get("discriminator", {}).get("propertyName")
                    )
                siblings = {key: value for key, value in node.items() if key != keyword}
                if any(
                    key in siblings
                    for key in (
                        "type",
                        "properties",
                        "additionalProperties",
                        "oneOf",
                        "anyOf",
                        "allOf",
                    )
                ):
                    return Intersection((combined, self.parse(siblings)))
                return combined
        kind = node.get("type")
        if isinstance(kind, list):
            return Union(
                tuple(
                    self.parse({**node, "type": part}) for part in cast(list[str], kind)
                )
            )
        if kind in ("string", "boolean", "null", "number", "integer"):
            if kind == "string":
                applicable: set[str] = {"minLength", "maxLength", "pattern"}
            elif kind in ("number", "integer"):
                applicable = {
                    "minimum",
                    "maximum",
                    "exclusiveMinimum",
                    "exclusiveMaximum",
                    "multipleOf",
                }
            else:
                applicable = set()
            return Scalar(
                kind,
                tuple(
                    (constraints[key], node[key])
                    for key in sorted(applicable & node.keys())
                ),
                node.get("format") if kind == "string" else None,
            )
        if kind == "array":
            if "prefixItems" in node:
                raise ContractError("Tuple schemas (prefixItems) are not supported")
            return Array(self.parse(node.get("items", {})))
        if kind == "object" or "properties" in node or "additionalProperties" in node:
            properties: Document = dict(node.get("properties", {}))
            required: list[str] = node.get("required", [])
            extra = node.get("additionalProperties", not properties)
            undeclared = set(required) - properties.keys()
            if undeclared and node.get("additionalProperties") is False:
                raise ContractError(
                    f"Required keys {sorted(undeclared)} are forbidden by "
                    "additionalProperties: false; declare them in properties."
                )
            properties.update(
                (name, node.get("additionalProperties", True))
                for name in sorted(undeclared)
            )
            return Object(
                tuple(
                    Field(
                        name,
                        self.parse(value),
                        name in required,
                        _literal(value["default"])
                        if isinstance(value, dict)
                        and "default" in value
                        and isinstance(
                            value["default"], str | int | float | bool | None
                        )
                        else None,
                    )
                    for name, value in sorted(properties.items())
                ),
                self.parse(extra) if extra is not False else None,
                node.get("additionalProperties") is False,
            )
        if set(node) <= {
            "title",
            "description",
            "default",
            "examples",
            "deprecated",
            "readOnly",
            "writeOnly",
        }:
            return Scalar("JsonValue")
        raise ContractError(f"Unsupported or ambiguous JSON Schema: {node!r}")


def _parameter_type(
    type_: Type,
    types: OpenApiTypes,
    seen: frozenset[str] = frozenset(),
    *,
    arrays: bool = True,
) -> bool:
    match type_:
        case Scalar(name=name):
            return name not in {"JsonValue", "never"}
        case LiteralType():
            return True
        case Array(item=item):
            return arrays and _parameter_type(item, types, seen, arrays=False)
        case Union(members=members):
            return all(
                _parameter_type(member, types, seen, arrays=arrays)
                for member in members
            )
        case Reference(name=name) if name not in seen:
            return _parameter_type(
                types.parse(types.pending[name]), types, seen | {name}, arrays=arrays
            )
        case _:
            return False


def _literal(value: Any) -> LiteralType:
    if value is not None and not isinstance(value, str | int | float | bool):
        raise ContractError("Object and array enum/const values are not supported")
    return LiteralType(value)


def _ref_constraint(key: str) -> bool:
    return key != "$ref" and key not in _REF_METADATA and not key.startswith("x-")
