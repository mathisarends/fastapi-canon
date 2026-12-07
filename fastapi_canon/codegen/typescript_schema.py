import json
import re
from collections.abc import Mapping
from typing import Any, Literal
from urllib.parse import unquote

from fastapi_canon.integrations.sse.codegen.names import identifier
from fastapi_canon.integrations.sse.codegen.openapi import resolve_pointer, resolve_ref

type SchemaUse = Literal["input", "output", "form"]


class SchemaTypes:
    def __init__(self, document: dict[str, Any]) -> None:
        if not re.fullmatch(
            r"3\.[012]\.\d+(?:[-+].+)?", str(document.get("openapi", ""))
        ):
            raise ValueError("The app SDK requires OpenAPI 3.0, 3.1 or 3.2")
        self.document = document
        self.schemas: dict[str, Any] = document.get("components", {}).get("schemas", {})
        self.names = {name: identifier(name, upper=True) for name in self.schemas}
        self.extra: dict[str, tuple[str, SchemaUse]] = {}
        self._directional = _directional_schemas(self.schemas)
        if len(set(self.names.values())) != len(self.names):
            raise ValueError(
                "OpenAPI component names collide after TypeScript normalization"
            )

    def definitions(self, shared: Mapping[str, tuple[str, str]]) -> str:
        lines = []
        for raw, name in sorted(self.names.items()):
            if raw in shared and raw not in self._directional:
                module, exported = shared[raw]
                symbol = name if name == exported else f"{exported} as {name}"
                lines.append(
                    f'import type {{ {symbol} }} from "./runtime/{module}.js";'
                )
                lines.append(f"export type {{ {name} }};")
            else:
                shape = self.expression(self.schemas[raw], prefix="")
                lines.append(f"export type {name} = {shape};")
        emitted: set[str] = set()
        while pending := sorted(self.extra.keys() - emitted):
            for name in pending:
                ref, use = self.extra[name]
                shape = self.expression(
                    resolve_pointer(self.document, ref), prefix="", use=use
                )
                lines.append(f"export type {name} = {shape};")
            emitted.update(pending)
        return "\n".join(lines or ["export {};"]) + "\n"

    def resolve(self, value: Any) -> Any:
        return resolve_ref(self.document, value)

    def expression(
        self, schema: Any, *, prefix: str = "M.", use: SchemaUse = "output"
    ) -> str:
        if schema is True or schema == {}:
            return "unknown"
        if schema is False:
            return "never"
        if not isinstance(schema, dict):
            raise ValueError(f"Invalid Schema Object: {schema!r}")
        parts: list[str] = []
        if "$ref" in schema:
            ref = schema["$ref"]
            parts.append(prefix + self._reference(ref, use=use))
        if "const" in schema:
            parts.append(_literal(schema["const"]))
        if "enum" in schema:
            parts.append(_union([_literal(value) for value in schema["enum"]]))
        for key in ("anyOf", "oneOf"):
            if key in schema:
                parts.append(
                    _union(
                        [
                            self.expression(s, prefix=prefix, use=use)
                            for s in schema[key]
                        ]
                    )
                )
        if "allOf" in schema:
            parts.extend(
                self.expression(s, prefix=prefix, use=use) for s in schema["allOf"]
            )
        kind = schema.get("type")
        kinds = kind if isinstance(kind, list) else [kind]
        if (
            kind is not None
            or "properties" in schema
            or "additionalProperties" in schema
        ):
            parts.append(
                _union([self._shape(k, schema, prefix=prefix, use=use) for k in kinds])
            )
        result = " & ".join(dict.fromkeys(parts)) or "unknown"
        return f"(({result}) | null)" if schema.get("nullable") else result

    def _reference(self, ref: str, *, use: SchemaUse) -> str:
        value = resolve_pointer(self.document, ref)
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
            return self.names[parts[2]]
        suffix = parts[2:] if parts[:2] == ["components", "schemas"] else parts
        name = (
            identifier(" ".join(suffix), upper=True)
            + {"form": "Form", "input": "Input", "output": ""}[use]
        )
        if name in self.names.values() or self.extra.setdefault(name, (ref, use)) != (
            ref,
            use,
        ):
            raise ValueError(f"OpenAPI reference names collide at {name}: {ref}")
        return name

    def _shape(
        self, kind: str | None, schema: dict[str, Any], *, prefix: str, use: SchemaUse
    ) -> str:
        match kind:
            case "integer" | "number":
                return "number"
            case "null" | "boolean":
                return kind
            case "string":
                binary = (
                    schema.get("format") == "binary"
                    or schema.get("contentMediaType") == "application/octet-stream"
                )
                return "globalThis.Blob" if use == "form" and binary else "string"
            case "array":
                items = schema.get("items", {})
                if "prefixItems" in schema:
                    parts = [
                        self.expression(s, prefix=prefix, use=use)
                        for s in schema["prefixItems"]
                    ]
                    minimum = schema.get("minItems", 0)
                    parts = [
                        v if i < minimum else f"({v})?" for i, v in enumerate(parts)
                    ]
                    if items is not False and schema.get("maxItems") != len(parts):
                        parts.append(
                            f"...({self.expression(items, prefix=prefix, use=use)})[]"
                        )
                    return "[" + ", ".join(parts) + "]"
                return f"({self.expression(items, prefix=prefix, use=use)})[]"
            case "object" | None:
                props = schema.get("properties", {})
                hidden = "writeOnly" if use == "output" else "readOnly"
                props = {
                    key: value
                    for key, value in props.items()
                    if hidden not in self._annotations(value)
                }
                required = schema.get("required", [])
                members = [
                    f"{json.dumps(k)}{'' if k in required else '?'}: {self.expression(v, prefix=prefix, use=use)}"
                    for k, v in props.items()
                ]
                extra = schema.get("additionalProperties", not members)
                if extra is not False:
                    extra_type = self.expression(extra, prefix=prefix, use=use)
                    # Known properties may have types outside additionalProperties.
                    members.append(
                        f"[key: string]: {extra_type if not members else 'unknown'}"
                    )
                return (
                    "{ " + "; ".join(members) + " }"
                    if members
                    else "{ [key: string]: never }"
                )
            case _:
                raise ValueError(f"Unsupported JSON Schema type: {kind!r}")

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
            schema = resolve_pointer(self.document, ref)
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


def _literal(value: Any) -> str:
    if isinstance(value, dict):
        return (
            "{ "
            + "; ".join(f"{json.dumps(k)}: {_literal(v)}" for k, v in value.items())
            + " }"
        )
    if isinstance(value, list):
        return "[" + ", ".join(_literal(v) for v in value) + "]"
    return json.dumps(value, allow_nan=False)


def _union(parts: list[str]) -> str:
    unique = list(dict.fromkeys(parts))
    if len(unique) == 1:
        return unique[0]
    return "(" + " | ".join(unique) + ")" if unique else "never"
