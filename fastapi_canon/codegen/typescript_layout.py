# Prettier-like line breaking for generated TypeScript. Multi-line results indent
# their later lines relative to the line they start on; the caller adds that
# line's own indentation.

import json
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi_canon.codegen.schema_emitter import property_name

# Prettier's default line width.
WIDTH = 80
# Statements in a generated class method start at this column.
BODY_INDENT = 4


def literal(value: Any, level: int, room: int) -> str:
    """Render JSON data, expanding what does not fit in ``room`` columns.

    ``level`` is the indentation of the line where the literal starts.
    """
    flat = _flat(value)
    if len(flat) <= room or not value or not isinstance(value, Mapping | list):
        return flat
    inner = level + 2
    if isinstance(value, Mapping):
        entries = [
            f"{property_name(key)}: "
            + literal(item, inner, WIDTH - inner - len(property_name(key)) - 3)
            for key, item in value.items()
        ]
        brackets = "{}"
    else:
        entries = [literal(item, inner, WIDTH - inner - 1) for item in value]
        brackets = "[]"
    body = ",\n".join("  " + entry.replace("\n", "\n  ") for entry in entries)
    return f"{brackets[0]}\n{body},\n{brackets[1]}"


def call(callee: str, arguments: Sequence[Any], level: int) -> str:
    """Render a call statement; string arguments are code, others JSON data."""
    flat = ", ".join(a if isinstance(a, str) else _flat(a) for a in arguments)
    line = f"{callee}({flat});"
    if level + len(line) <= WIDTH and "\n" not in line:
        return line
    inner = level + 2
    rendered = [
        a if isinstance(a, str) else literal(a, inner, WIDTH - inner - 1)
        for a in arguments
    ]
    body = ",\n".join("  " + a.replace("\n", "\n  ") for a in rendered)
    return f"{callee}(\n{body},\n);"


def _flat(value: Any) -> str:
    if isinstance(value, Mapping):
        if not value:
            return "{}"
        items = (f"{property_name(k)}: {_flat(v)}" for k, v in value.items())
        return "{ " + ", ".join(items) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(map(_flat, value)) + "]"
    return json.dumps(value)
