import json
import re
from typing import Any, Literal, NamedTuple
from urllib.parse import unquote

from pydantic import JsonValue

from fastapi_canon.codegen.errors import ClientNameError, UnsupportedContractError
from fastapi_canon.codegen.features import Features
from fastapi_canon.codegen.identifiers import schema_name, typescript_fields
from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.codegen.openapi import resolve_pointer, resolve_ref
from fastapi_canon.codegen.schema_emitter import SchemaEmitter

from .modules import client_type

_SCHEMA_SUFFIX = {"form": "Form", "input": "Input", "output": ""}

type SchemaUse = Literal["input", "output", "form"]


class Declaration(NamedTuple):
    source: str
    dependencies: frozenset[str]


class SchemaTypes:
    def __init__(self, document: dict[str, Any], models: SdkModels) -> None:
        self.document = document
        self.models = models
        self._document = {
            **document,
            "components": {**document.get("components", {}), "schemas": models.schemas},
        }
        self._dependencies: set[str] = set()
        self.brands: dict[str, str] = {}
        self._extra: dict[str, tuple[str, SchemaUse]] = {}
        self._directional = _directional_schemas(models.schemas)

    def definitions(self, features: Features) -> dict[str, Declaration]:
        blocks = {}
        models = self.models
        for raw, name in sorted(models.names.items()):
            self._dependencies.clear()
            schema = models.schemas[raw]
            if base := models.embedded.get(raw):
                self._dependencies.add(models.names[base])
                properties = typescript_fields(schema["properties"], owner=name)
                keys = " | ".join(json.dumps(key) for key in properties.values())
                shape = (
                    f"globalThis.Pick<{models.names[base]}, {keys}> & {{status?: "
                    f"never; [key: string]: unknown}}"
                )
            else:
                shape = self.expression(schema, local=True)
            blocks[name] = Declaration(
                f"export type {name} = {shape};", frozenset(self._dependencies)
            )
        emitted: set[str] = set()
        while pending := sorted(self._extra.keys() - emitted):
            for name in pending:
                self._dependencies.clear()
                ref, use = self._extra[name]
                if ref.startswith("#/components/schemas/"):
                    raw = (
                        unquote(ref.split("/")[3]).replace("~1", "/").replace("~0", "~")
                    )
                    features.use(name, features.owner(models.names[raw]))
                shape = self.expression(
                    resolve_pointer(self._document, ref), use=use, local=True
                )
                blocks[name] = Declaration(
                    f"export type {name} = {shape};", frozenset(self._dependencies)
                )
            emitted.update(pending)
        if conflicts := self.brands.keys() & self._extra.keys():
            raise ClientNameError(f"Brand collides with schema: {min(conflicts)}")
        return blocks

    def model(self, name: str, *, local: bool = False) -> str:
        self._dependencies.add(name)
        return name if local else client_type(name)

    def take_dependencies(self) -> frozenset[str]:
        names = frozenset(self._dependencies)
        self._dependencies.clear()
        return names

    def resolve(self, value: Any) -> Any:
        return resolve_ref(self.document, value)

    def expression(
        self, schema: Any, *, use: SchemaUse = "output", local: bool = False
    ) -> str:
        emitter = SchemaEmitter(
            self.models.names,
            error=UnsupportedContractError,
            reference=lambda ref: self.model(
                self._reference(ref, use=use), local=local
            ),
            project=lambda node: self._project(node, use, local=local),
            binary=use == "form",
        )
        return emitter.type(schema)

    def _project(
        self, node: dict[str, Any], use: SchemaUse, *, local: bool
    ) -> dict[str, JsonValue] | str:
        if node.pop("nullable", False):
            return {"anyOf": [node, {"type": "null"}]}
        if "x-canon-brand" in node:
            return self.model(self.brand(node), local=local)
        if "prefixItems" in node:
            node.setdefault("minItems", 0)
        if "additionalProperties" in node:
            node.setdefault("type", "object")
        constraints = [
            key
            for key in ("$ref", "const", "enum", "anyOf", "oneOf", "allOf")
            if key in node
        ]
        if constraints:
            nested = "properties" in node or "items" in node
            typed = "type" in node and constraints[0] not in {"const", "enum"}
            if len(constraints) > 1 or nested or typed:
                parts: list[JsonValue] = [{key: node.pop(key)} for key in constraints]
                return {"allOf": [*parts, node]}
        if "properties" in node and not isinstance(node.get("type"), list):
            hidden = "writeOnly" if use == "output" else "readOnly"
            names = typescript_fields(
                node["properties"], owner=node.get("title", "object")
            )
            if "required" in node:
                node["required"] = [names.get(key, key) for key in node["required"]]
            node["properties"] = {
                names[key]: value
                for key, value in node["properties"].items()
                if hidden not in self._annotations(value)
            }
            if node.get("additionalProperties") is True and node["properties"]:
                node["additionalProperties"] = {}
        return node

    def brand(self, node: dict[str, Any]) -> str:
        name = node["x-canon-brand"]
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Z][A-Za-z0-9_]*", name)
            or name == "Record"
        ):
            raise ClientNameError(f"Invalid TypeScript x-canon-brand name: {name!r}")
        kind = node.get("type")
        if kind == "string" and node.get("format") == "uuid":
            kind = "uuid"
        elif kind not in ("integer", "string") or node.get("format") == "binary":
            raise UnsupportedContractError(
                f"Unsupported x-canon-brand schema for {name}"
            )
        if self.brands.setdefault(name, kind) != kind:
            raise UnsupportedContractError(
                f"Inconsistent x-canon-brand schema for {name}"
            )
        return name

    def _reference(self, ref: str, *, use: SchemaUse) -> str:
        value = resolve_pointer(self._document, ref)
        if isinstance(value, dict) and "$ref" in value:
            self._annotations(value)
        parts = [
            key.replace("~1", "/").replace("~0", "~")
            for key in unquote(ref[2:]).split("/")
        ]
        if len(parts) == 3 and parts[:2] == ["components", "schemas"]:
            base = self.models.names[parts[2]]
            if use == "output" or (
                use == "input" and parts[2] not in self._directional
            ):
                return base
        else:
            base = schema_name(
                " ".join(parts[2:] if parts[:2] == ["components", "schemas"] else parts)
            )
        name = base + _SCHEMA_SUFFIX[use]
        if name in self.models.reserved or self._extra.setdefault(name, (ref, use)) != (
            ref,
            use,
        ):
            raise ClientNameError(f"OpenAPI reference names collide at {name}: {ref}")
        return name

    def _annotations(self, schema: Any) -> set[str]:
        annotations: set[str] = set()
        visited: set[str] = set()
        while isinstance(schema, dict):
            annotations.update(
                key for key in ("readOnly", "writeOnly") if schema.get(key) is True
            )
            if "$ref" not in schema:
                break
            ref = schema["$ref"]
            if ref in visited:
                raise UnsupportedContractError(
                    f"Cyclic OpenAPI schema reference: {ref}"
                )
            visited.add(ref)
            schema = resolve_pointer(self._document, ref)
        return annotations


def _directional_schemas(schemas: dict[str, Any]) -> set[str]:
    dependencies: dict[str, set[str]] = {}
    marked = set()
    for name, schema in schemas.items():
        pending = [schema]
        refs = set()
        while pending:
            match value := pending.pop():
                case list():
                    pending.extend(value)
                case dict():
                    if value.get("readOnly") is True or value.get("writeOnly") is True:
                        marked.add(name)
                    if "$ref" in value:
                        parts = unquote(value["$ref"]).split("/")
                        if parts[:3] == ["#", "components", "schemas"]:
                            refs.add(parts[3].replace("~1", "/").replace("~0", "~"))
                    pending.extend(value.values())
        dependencies[name] = refs
    while (
        parents := {name for name, refs in dependencies.items() if refs & marked}
        - marked
    ):
        marked.update(parents)
    return marked
