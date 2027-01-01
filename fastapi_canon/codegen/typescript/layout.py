import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from fastapi_canon.codegen.schema_emitter import property_name

WIDTH = 80
BODY_INDENT = 4


@dataclass(frozen=True, slots=True, kw_only=True)
class Code:
    text: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Argument:
    text: str
    wrapped: tuple[str, ...] = ()


def arrow(
    pad: str,
    head: str,
    arguments: Sequence[Argument],
    *,
    body: Callable[[int], list[str]],
) -> list[str]:
    lines = [f"{pad}{head}({', '.join(a.text for a in arguments)}) =>"]
    if len(lines[0]) > WIDTH:
        lines = _parameters(pad, head, arguments)
    inline = body(len(lines[-1]) + 1)
    if len(inline) == 1:
        lines[-1] += f" {inline[0]},"
        return lines
    block = body(len(pad) + 2)
    return [*lines, *(f"{pad}  {line}" for line in block[:-1]), f"{pad}  {block[-1]},"]


def _parameters(pad: str, head: str, arguments: Sequence[Argument]) -> list[str]:
    match arguments:
        case [Argument(wrapped=(opening, *fields, "}"))] if opening.endswith(": {"):
            return [
                f"{pad}{head}({opening}",
                *(pad + field for field in fields),
                f"{pad}}}) =>",
            ]
    lines = [f"{pad}{head}("]
    for argument in arguments:
        if argument.wrapped and len(f"{pad}  {argument.text},") > WIDTH:
            lines += [f"{pad}  {line}" for line in argument.wrapped]
            lines[-1] += ","
        else:
            lines.append(f"{pad}  {argument.text},")
    return [*lines, f"{pad}) =>"]


def call(callee: str, arguments: Sequence[Any], level: int) -> str:
    flat = ", ".join(map(_flat_argument, arguments))
    line = f"{callee}({flat});"
    if level + len(line) <= WIDTH:
        return line
    *leading, last = arguments
    if isinstance(last, Mapping) and last and all(isinstance(a, str) for a in leading):
        head = f"{callee}({''.join(a + ', ' for a in leading)}"
        if level + len(head) + 1 <= WIDTH:
            return head + literal(last, level, 0) + ");"
    inner = level + 2
    rendered = [_literal_argument(a, inner) for a in arguments]
    body = ",\n".join("  " + a.replace("\n", "\n  ") for a in rendered)
    return f"{callee}(\n{body},\n);"


def literal(value: Any, level: int, room: int) -> str:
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


def _flat_argument(argument: Any) -> str:
    if isinstance(argument, str):
        return argument
    return _flat(argument)


def _flat_entry(key: Any, item: Any) -> str:
    if isinstance(key, Code):
        return key.text
    return f"{property_name(key)}: {_flat(item)}"


def _flat(value: Any) -> str:
    match value:
        case Code():
            return value.text
        case Mapping() if not value:
            return "{}"
        case Mapping():
            items = (_flat_entry(k, v) for k, v in value.items())
            return "{ " + ", ".join(items) + " }"
        case list():
            return "[" + ", ".join(map(_flat, value)) + "]"
    return json.dumps(value)


def _literal_argument(argument: Any, level: int) -> str:
    if isinstance(argument, str):
        return argument
    return literal(argument, level, WIDTH - level - 1)
