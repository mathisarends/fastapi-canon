import json
import posixpath
import re
from collections.abc import Iterable, Mapping

from fastapi_canon.codegen import schema_name
from fastapi_canon.websockets.codegen.ir import ConnectionDecl, ConnectionVariableDecl


def esm_imports(content: str, path: str, files: Mapping[str, str]) -> str:
    def module(match: re.Match[str]) -> str:
        value = match.group(2)
        if not value.startswith(".") or value.endswith(".js"):
            return match.group(0)
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), value))
        if resolved + ".ts" in files:
            value += ".js"
        elif resolved + "/index.ts" in files:
            value += "/index.js"
        return match.group(1) + json.dumps(value) + match.group(3)

    return re.sub(r'(\bfrom\s+)["\']([^"\']+)["\'](;?)', module, content)


TS_WIDTH = 80


def value_import(names: Iterable[str], module: str) -> str:
    values = list(names)
    inline = f'import {{ {", ".join(values)} }} from "{module}";'
    if len(inline) <= 80:
        return inline
    body = "\n".join(f"  {name}," for name in values)
    return f'import {{\n{body}\n}} from "{module}";'


def type_import(names: Iterable[str], module: str) -> str:
    values = sorted(set(names))
    inline = f'import type {{ {", ".join(values)} }} from "{module}";'
    if len(inline) <= 80:
        return inline
    body = "\n".join(f"  {name}," for name in values)
    return f'import type {{\n{body}\n}} from "{module}";'


def union_alias(name: str, values: Iterable[str]) -> str:
    members = [ts_literal(value) for value in values]
    inline = f"export type {name} = {' | '.join(members)};"
    if len(inline) <= TS_WIDTH:
        return inline
    return f"export type {name} =\n" + "\n".join(f"  | {m}" for m in members) + ";"


def schema_array(schemas: Iterable[str]) -> str:
    values = [ts_literal(value) for value in schemas]
    inline = f"      schemas: [{', '.join(values)}],"
    if len(inline) <= TS_WIDTH:
        return inline
    body = "".join(f"        {value},\n" for value in values)
    return f"      schemas: [\n{body}      ],"


def enum_type_alias(name: str) -> str:
    name = schema_name(name)
    prefix = f"export type {name} ="
    target = f"(typeof {name})[keyof typeof {name}];"
    inline = f"{prefix} {target}"
    return inline if len(inline) <= TS_WIDTH else f"{prefix}\n  {target}"


def connection_variable_type(variable: ConnectionVariableDecl) -> str:
    if variable.enum:
        return " | ".join(ts_literal(value) for value in variable.enum)
    return "string"


def connection_subprotocols(connection: ConnectionDecl) -> str:
    if connection.transport is None:
        return "[]"
    return array(connection.transport.subprotocols)


def array(values: Iterable[object]) -> str:
    return "[" + ", ".join(ts_literal(value) for value in values) + "]"


def ts_literal(value: object) -> str:
    if value is None:
        return "undefined"
    if isinstance(value, bool):
        return str(value).lower()
    return json.dumps(value)


def comment(value: str) -> str:
    return " ".join(value.split()).replace("*/", "* /")
