import json
import re
from typing import Any, Literal
from urllib.parse import unquote

from fastapi_canon.codegen.schema_emitter import SchemaEmitter
from fastapi_canon.codegen.sdk_models import SdkModels
from fastapi_canon.integrations.sse.codegen.names import identifier
from fastapi_canon.integrations.sse.codegen.openapi import resolve_pointer, resolve_ref

type SchemaUse = Literal["input", "output", "form"]


class SchemaTypes:
    def __init__(self, document: dict[str, Any], models: SdkModels) -> None:
        if not re.fullmatch(
            r"3\.[012]\.\d+(?:[-+].+)?", str(document.get("openapi", ""))
        ):
            raise ValueError("The app SDK requires OpenAPI 3.0, 3.1 or 3.2")
        self.document = document
        self.models = models
        self._document = {
            **document,
            "components": {**document.get("components", {}), "schemas": models.schemas},
        }
        # Counts named model references, so callers can tell whether they used any.
        self.references = 0
        self._extra: dict[str, tuple[str, SchemaUse]] = {}
        self._directional = _directional_schemas(models.schemas)

    def definitions(self) -> str:
        lines = []
        for raw, name in sorted(self.models.names.items()):
            schema = self.models.schemas[raw]
            if base := self.models.embedded.get(raw):
                keys = " | ".join(json.dumps(key) for key in schema["properties"])
                shape = f"globalThis.Pick<{self.models.names[base]}, {keys}> & {{status?: never; [key: string]: unknown}}"
            else:
                shape = self.expression(schema, prefix="")
            lines.append(f"export type {name} = {shape};")
        emitted: set[str] = set()
        while pending := sorted(self._extra.keys() - emitted):
            for name in pending:
                ref, use = self._extra[name]
                shape = self.expression(
                    resolve_pointer(self._document, ref), prefix="", use=use
                )
                lines.append(f"export type {name} = {shape};")
            emitted.update(pending)
        return "\n".join(lines or ["export {};"]) + "\n"

    def resolve(self, value: Any) -> Any:
        return resolve_ref(self.document, value)

    def expression(
        self, schema: Any, *, prefix: str = "M.", use: SchemaUse = "output"
    ) -> str:
        emitter = SchemaEmitter(
            self.models.names,
            prefix,
            reference=lambda ref: self._reference(ref, use=use),
            project=lambda node: self._project(node, use),
            binary=use == "form",
        )
        return emitter.type(schema)

    def _project(self, node: dict[str, Any], use: SchemaUse) -> dict[str, Any]:
        if node.pop("nullable", False):
            return {"anyOf": [node, {"type": "null"}]}
        if "properties" in node:
            hidden = "writeOnly" if use == "output" else "readOnly"
            node["properties"] = {
                key: value
                for key, value in node["properties"].items()
                if hidden not in self._annotations(value)
            }
            if node.get("additionalProperties") is True and node["properties"]:
                node["additionalProperties"] = {}
        if "prefixItems" in node:
            node.setdefault("minItems", 0)
        if "additionalProperties" in node:
            node.setdefault("type", "object")
        constraints = [
            key
            for key in ("$ref", "const", "enum", "anyOf", "oneOf", "allOf")
            if key in node
        ]
        if len(constraints) > 1 or (
            constraints
            and (
                "properties" in node
                or "items" in node
                or ("type" in node and constraints[0] not in {"const", "enum"})
            )
        ):
            parts = [{key: node.pop(key)} for key in constraints]
            return {"allOf": [*parts, node]}
        return node

    def _reference(self, ref: str, *, use: SchemaUse) -> str:
        self.references += 1
        value = resolve_pointer(self._document, ref)
        if isinstance(value, dict) and "$ref" in value:
            self._annotations(value)
        parts = [
            key.replace("~1", "/").replace("~0", "~")
            for key in unquote(ref[2:]).split("/")
        ]
        if (
            len(parts) == 3
            and parts[:2] == ["components", "schemas"]
            and (
                use == "output"
                or (use == "input" and parts[2] not in self._directional)
            )
        ):
            return self.models.names[parts[2]]
        base = (
            self.models.names[parts[2]]
            if len(parts) == 3 and parts[:2] == ["components", "schemas"]
            else identifier(
                " ".join(
                    parts[2:] if parts[:2] == ["components", "schemas"] else parts
                ),
                upper=True,
            )
        )
        name = base + {"form": "Form", "input": "Input", "output": ""}[use]
        if name in self.models.reserved or self._extra.setdefault(name, (ref, use)) != (
            ref,
            use,
        ):
            raise ValueError(f"OpenAPI reference names collide at {name}: {ref}")
        return name

    def _annotations(self, schema: Any) -> set[str]:
        # JSON Schema references may end in true or false. OpenAPI Reference
        # Objects used for parameters and responses must instead end in objects.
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
                raise ValueError(f"Cyclic OpenAPI schema reference: {ref}")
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
            value = pending.pop()
            if isinstance(value, list):
                pending.extend(value)
            elif isinstance(value, dict):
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
