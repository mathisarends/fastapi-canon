# Prettier-like line breaking for generated TypeScript. Multi-line results indent
# their later lines relative to the line they start on; the caller adds that
# line's own indentation.

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from fastapi_canon.codegen.schema_emitter import property_name

# Prettier's default line width.
WIDTH = 80
# Statements in a generated class method start at this column.
BODY_INDENT = 4


@dataclass(frozen=True, slots=True, kw_only=True)
class Code:
    """TypeScript emitted as written; as an object key it is a whole entry."""

    text: str


def call(callee: str, arguments: Sequence[Any], level: int) -> str:
    """Render a call statement; string arguments are code, others are literals."""
    flat = ", ".join(a if isinstance(a, str) else _flat(a) for a in arguments)
    line = f"{callee}({flat});"
    if level + len(line) <= WIDTH:
        return line
    *leading, last = arguments
    # Like Prettier, keep a trailing object on the call line and expand it.
    if isinstance(last, Mapping) and last and all(isinstance(a, str) for a in leading):
        head = f"{callee}({''.join(a + ', ' for a in leading)}"
        if level + len(head) + 1 <= WIDTH:
            return head + literal(last, level, 0) + ");"
    inner = level + 2
    rendered = [
        a if isinstance(a, str) else literal(a, inner, WIDTH - inner - 1)
        for a in arguments
    ]
    body = ",\n".join("  " + a.replace("\n", "\n  ") for a in rendered)
    return f"{callee}(\n{body},\n);"


def literal(value: Any, level: int, room: int) -> str:
    """Render an object or array, expanding what does not fit in ``room`` columns.

    ``level`` is the indentation of the line where the literal starts. Strings
    are data unless wrapped in ``Code``.
    """
    flat = _flat(value)
    if len(flat) <= room or not value or not isinstance(value, Mapping | list):
        return flat
    inner = level + 2
    if isinstance(value, Mapping):
        entries = [_entry(key, item, inner) for key, item in value.items()]
        brackets = "{}"
    else:
        entries = [literal(item, inner, WIDTH - inner - 1) for item in value]
        brackets = "[]"
    body = ",\n".join("  " + entry.replace("\n", "\n  ") for entry in entries)
    return f"{brackets[0]}\n{body},\n{brackets[1]}"


def _entry(key: Any, item: Any, level: int) -> str:
    if isinstance(key, Code):
        return key.text
    name = property_name(key)
    return f"{name}: " + literal(item, level, WIDTH - level - len(name) - 3)


def _flat(value: Any) -> str:
    if isinstance(value, Code):
        return value.text
    if isinstance(value, Mapping):
        if not value:
            return "{}"
        items = (
            k.text if isinstance(k, Code) else f"{property_name(k)}: {_flat(v)}"
            for k, v in value.items()
        )
        return "{ " + ", ".join(items) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(map(_flat, value)) + "]"
    return json.dumps(value)
