from __future__ import annotations

import builtins
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

_IDENTIFIER = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


def typescript_doc(text: str | None, indent: str) -> str:
    if not text:
        return ""
    lines = text.replace("*/", "*\\/").strip().splitlines()
    if len(lines) == 1:
        return f"{indent}/** {lines[0]} */\n"
    body = "\n".join(f"{indent} *{' ' + line if line else ''}" for line in lines)
    return f"{indent}/**\n{body}\n{indent} */\n"


def schema_description(schema: Any) -> str | None:
    if not isinstance(schema, Mapping):
        return None
    description = schema.get("description")
    return description if isinstance(description, str) else None


def property_name(name: str) -> str:
    if name == "__proto__":
        return '["__proto__"]'
    return name if _IDENTIFIER.fullmatch(name) else json.dumps(name)


@dataclass(frozen=True, slots=True, kw_only=True)
class SharedModels:
    module: str
    names: Mapping[str, str]

    def alias(self, local: str, key: str) -> str:
        return (
            f"export type {local} = "
            f"import({json.dumps(self.module)}).{self.names[key]};"
        )


class SchemaEmitter:
    def __init__(
        self,
        names: Mapping[str, str],
        prefix: str = "",
        *,
        error: builtins.type[ValueError] = ValueError,
        reference: Callable[[str], str] | None = None,
        project: Callable[[dict[str, Any]], dict[str, Any] | str] | None = None,
        binary: bool = False,
    ) -> None:
        self.error = error
        self.reference = reference
        self._project = project
        self.binary = binary
        self.names = names
        self.prefix = prefix

    def scoped(self, prefix: str) -> SchemaEmitter:
        return SchemaEmitter(
            self.names,
            prefix,
            error=self.error,
            reference=self.reference,
            project=self._project,
            binary=self.binary,
        )

    def type(self, schema: Any, indent: str = "") -> str:  # noqa: C901, PLR0911, PLR0912 -- one branch per schema form
        if schema is True or schema is None:
            return "unknown"
        if schema is False:
            return "never"
        if not isinstance(schema, Mapping):
            raise self.error(f"Invalid JSON Schema: {schema!r}")
        if self._project is not None:
            schema = self._project(dict(schema))
            if isinstance(schema, str):
                return self.prefix + schema
        if "$ref" in schema:
            reference = schema["$ref"]
            if self.reference is not None:
                return self.prefix + self.reference(reference)
            prefix = "#/definitions/"
            if not isinstance(reference, str) or not reference.startswith(prefix):
                raise self.error(f"Unsupported schema reference {reference!r}")
            target = reference.removeprefix(prefix)
            if target not in self.names:
                raise self.error(f"Unknown schema reference {reference!r}")
            return self.prefix + self.names[target]
        if "const" in schema:
            return _literal(schema["const"], self.error)
        if "enum" in schema:
            values = schema["enum"]
            if not isinstance(values, list) or not values:
                return "never"
            literals = [_literal(value, self.error) for value in values]
            return _union(literals)
        for key in ("anyOf", "oneOf"):
            if key in schema:
                alternatives = [self.type(item, indent) for item in schema[key]]
                return _union(alternatives)
        if "allOf" in schema:
            parts = [self.type(item, indent) for item in schema["allOf"]]
            return " & ".join(_wrap(part) for part in parts) if parts else "unknown"
        kind = schema.get("type")
        if isinstance(kind, list):
            alternatives = [
                self.type({**schema, "type": item}, indent) for item in kind
            ]
            return _union(alternatives)
        if kind == "string":
            if self.binary and (
                schema.get("format") == "binary"
                or schema.get("contentMediaType") == "application/octet-stream"
            ):
                return "globalThis.Blob"
            return "string"
        if kind in ("integer", "number"):
            return "number"
        if kind == "boolean":
            return "boolean"
        if kind == "null":
            return "null"
        if kind == "array":
            return self._array(schema, indent)
        if kind == "object" or "properties" in schema:
            return self._object_body(schema, indent)
        return "unknown"

    def _object_body(self, schema: Mapping[str, Any], indent: str) -> str:
        properties: Mapping[str, Any] = schema.get("properties", {})
        required = set(schema.get("required", ()))
        additional = schema.get("additionalProperties", True)
        if not properties:
            record = (
                "globalThis.Record" if "Record" in self.names.values() else "Record"
            )
            if additional is False:
                return f"{record}<string, never>"
            if additional is True:
                return f"{record}<string, unknown>"
            return f"{{ [key: string]: {self.type(additional, indent)} }}"
        inner = indent + "  "
        lines = ["{"]
        for name, item in properties.items():
            optional = "" if name in required else "?"
            lines.append(typescript_doc(schema_description(item), inner).rstrip("\n"))
            lines.append(
                f"{inner}{property_name(name)}{optional}: {self.type(item, inner)};"
            )
        if additional is not True and additional is not False:
            lines.append(f"{inner}[key: string]: unknown;")
        lines.append(f"{indent}}}")
        return "\n".join(line for line in lines if line)

    def _array(self, schema: Mapping[str, Any], indent: str) -> str:
        prefix_items = schema.get("prefixItems")
        items = schema.get("items", True)
        if isinstance(prefix_items, list):
            elements = [self.type(item, indent) for item in prefix_items]
            minimum = schema.get("minItems", len(elements))
            optional = [f"{_wrap(element)}?" for element in elements[minimum:]]
            rendered = [*elements[:minimum], *optional]
            if items is not False and schema.get("maxItems") != len(elements):
                rendered.append(f"...{_wrap(self.type(items, indent))}[]")
            return f"[{', '.join(rendered)}]"
        return f"{_wrap(self.type(items, indent))}[]"


def _literal(value: Any, error: type[ValueError]) -> str:
    if value is None or isinstance(value, bool | int | float | str):
        return json.dumps(value)
    raise error(f"Unsupported literal {value!r}")


def _union(parts: Sequence[str]) -> str:
    unique = list(dict.fromkeys(parts))
    if "unknown" in unique:
        return "unknown"
    return " | ".join(unique) if unique else "never"


def _wrap(part: str) -> str:
    if " | " in part or " & " in part or part.startswith("..."):
        return f"({part})"
    return part
