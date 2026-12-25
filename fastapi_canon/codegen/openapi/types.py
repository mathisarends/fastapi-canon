from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Literal, cast

from fastapi_canon.codegen.identifiers import schema_name

from .document import ContractError, Document, resolve_pointer, resolve_ref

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


@dataclass(frozen=True, slots=True, kw_only=True)
class Scalar:
    name: Literal[
        "string", "integer", "number", "boolean", "null", "never", "JsonValue"
    ]
    constraints: tuple[tuple[str, str | int | float], ...] = ()
    format: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LiteralType:
    value: str | int | float | bool | None


@dataclass(frozen=True, slots=True, kw_only=True)
class EnumMember:
    name: str
    value: str


@dataclass(frozen=True, slots=True, kw_only=True)
class StringEnum:
    members: tuple[EnumMember, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class EnumAlias:
    target: str


@dataclass(frozen=True, slots=True, kw_only=True)
class EnumValue:
    enum: str
    member: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Reference:
    name: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Array:
    item: Type


@dataclass(frozen=True, slots=True, kw_only=True)
class Field:
    name: str
    type: Type
    required: bool
    default: LiteralType | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Object:
    fields: tuple[Field, ...]
    additional: Type | None = None
    additional_forbidden: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class Union:
    members: tuple[Type, ...]
    discriminator: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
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


@dataclass(frozen=True, slots=True, kw_only=True)
class Declaration:
    name: str
    type: Type


class OpenApiTypes:
    def __init__(self, document: Document) -> None:
        self.document = document
        self.names: dict[str, str] = {}
        self.pending: dict[str, Document | bool] = {}

    def declarations(self) -> tuple[Declaration, ...]:
        result: dict[str, Declaration] = {}
        while todo := sorted(set(self.pending) - set(result)):
            for name in todo:
                result[name] = Declaration(
                    name=name, type=self.parse(self.pending[name])
                )
        return tuple(result[name] for name in sorted(result))

    def http_problems(
        self,
        media_type: str,
        schema: Document | bool,  # noqa: FBT001 -- JSON Schema allows boolean schemas
    ) -> Iterator[tuple[str, Type]]:
        media = media_type.partition(";")[0].strip().lower()
        if media != "application/problem+json" or isinstance(schema, bool):
            return
        root = resolve_ref(self.document, schema)
        for variant in root.get("oneOf") or root.get("anyOf") or [schema]:
            if isinstance(variant, bool):
                continue
            shape = resolve_ref(self.document, variant)
            type_field = shape.get("properties", {}).get("type")
            if not isinstance(type_field, dict):
                continue
            uri = cast(Document, type_field).get("const")
            if isinstance(uri, str):
                yield uri, self.parse(variant)

    def parse(self, schema: Any) -> Type:  # noqa: C901, PLR0911, PLR0912, PLR0915 -- one branch per schema form
        if schema is True or schema == {}:
            return Scalar(name="JsonValue")
        if schema is False:
            return Scalar(name="never")
        if not isinstance(schema, dict):
            raise ContractError(f"Expected a Schema Object, got {schema!r}")
        node = cast(Document, schema)
        if "$ref" in node:
            ref: str = node["$ref"]
            if not ref.startswith("#/components/schemas/"):
                raise ContractError(
                    f"Type references must point to components/schemas: {ref}"
                )
            ref_constraints = sorted(key for key in node if _ref_constraint(key))
            if ref_constraints:
                raise ContractError(
                    f"Unsupported constraints alongside $ref {ref}: {ref_constraints}. "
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
                    return Scalar(name="JsonValue")
                raise ContractError(f"{ref} collides with the SDK's built-in JsonValue")
            previous = self.names.get(name)
            if previous is not None and previous != ref:
                if previous.rsplit("/", 1)[-1] == ref.rsplit("/", 1)[-1] and json.dumps(
                    self.pending[name], sort_keys=True
                ) == json.dumps(target, sort_keys=True):
                    return Reference(name=name)
                raise ContractError(
                    f"Schema name collision for {name}: {previous} and {ref}"
                )
            self.names[name] = ref
            self.pending[name] = target
            return Reference(name=name)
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
            return Union(members=tuple(_literal(value) for value in node["enum"]))
        for keyword in ("oneOf", "anyOf", "allOf"):
            if keyword in node:
                members = tuple(self.parse(part) for part in node[keyword])
                if keyword == "allOf":
                    combined: Type = Intersection(members=members)
                else:
                    combined = Union(
                        members=members,
                        discriminator=node.get("discriminator", {}).get("propertyName"),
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
                    return Intersection(members=(combined, self.parse(siblings)))
                return combined
        kind = node.get("type")
        if isinstance(kind, list):
            return Union(
                members=tuple(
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
                name=kind,
                constraints=tuple(
                    (constraints[key], node[key])
                    for key in sorted(applicable & node.keys())
                ),
                format=node.get("format") if kind == "string" else None,
            )
        if kind == "array":
            if "prefixItems" in node:
                raise ContractError("Tuple schemas (prefixItems) are not supported")
            return Array(item=self.parse(node.get("items", {})))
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
                fields=tuple(
                    Field(
                        name=name,
                        type=self.parse(value),
                        required=name in required,
                        default=_literal(value["default"])
                        if isinstance(value, dict)
                        and "default" in value
                        and isinstance(
                            value["default"], str | int | float | bool | None
                        )
                        else None,
                    )
                    for name, value in sorted(properties.items())
                ),
                additional=self.parse(extra) if extra is not False else None,
                additional_forbidden=node.get("additionalProperties") is False,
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
            return Scalar(name="JsonValue")
        raise ContractError(f"Unsupported or ambiguous JSON Schema: {node!r}")


def _literal(value: Any) -> LiteralType:
    if value is not None and not isinstance(value, str | int | float | bool):
        raise ContractError("Object and array enum/const values are not supported")
    return LiteralType(value=value)


def _ref_constraint(key: str) -> bool:
    return key != "$ref" and key not in _REF_METADATA and not key.startswith("x-")
