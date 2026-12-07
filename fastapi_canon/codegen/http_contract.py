import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from fastapi_canon.codegen.typescript_schema import SchemaTypes
from fastapi_canon.integrations.sse.codegen.names import identifier

_METHODS = frozenset(
    {"get", "head", "post", "put", "patch", "delete", "options", "trace"}
)


@dataclass(frozen=True, slots=True, kw_only=True)
class SdkOperation:
    path: tuple[str, ...]
    source: str
    expression: str
    descriptor: dict[str, Any] | None = None


def http_operations(types: SchemaTypes) -> Iterator[SdkOperation]:
    for path, raw_item in types.document.get("paths", {}).items():
        if (
            not path.startswith("/")
            or re.search(r"[?#\\\x00-\x20]", path)
            or any(p in {".", ".."} for p in path.split("/"))
        ):
            raise ValueError(f"Invalid HTTP contract path: {path!r}")
        item = types.resolve(raw_item)
        for method, operation in item.items():
            if method not in _METHODS:
                continue
            try:
                result = _operation(types, item, operation, path=path, method=method)
            except ValueError as error:
                raise ValueError(f"{method.upper()} {path}: {error}") from error
            if result is not None:
                yield result


def _operation(
    types: SchemaTypes,
    item: dict[str, Any],
    op: dict[str, Any],
    *,
    path: str,
    method: str,
) -> SdkOperation | None:
    result_types, responses = _responses(types, op, method)
    if any("text/event-stream" in content for content in responses.values()):
        if sum(len(content) for content in responses.values()) != 1:
            raise ValueError(
                "Mixed SSE and ordinary HTTP success representations need separate operations"
            )
        return None
    if method == "trace":
        raise ValueError("Fetch does not support TRACE")
    if not op.get("responses"):
        raise ValueError("Declare at least one HTTP response")
    source = op.get("operationId")
    if not isinstance(source, str) or not source:
        raise ValueError("Expected a non-empty operationId")
    inputs, parameters, required = _parameters(types, item, op, path=path)
    request = types.resolve(op.get("requestBody", {}))
    if request and method in {"get", "head"}:
        raise ValueError("Fetch cannot send a body with GET or HEAD")
    body, media = _body(types, request)
    if body:
        inputs.append(body)
        required |= bool(request.get("required"))
    descriptor = {
        "method": method.upper(),
        "path": path,
        "parameters": parameters,
        "media": media,
        "bodyRequired": bool(request.get("required")),
        "responses": responses,
        "accept": ", ".join(
            dict.fromkeys(media for content in responses.values() for media in content)
        ),
    }
    field_type = "{ " + "; ".join(inputs) + " }"
    argument = f"input: {field_type}{'' if required else ' = {}'}, " if inputs else ""
    payload = "input" if inputs else "{}"
    result = " | ".join(dict.fromkeys(result_types)) or "never"
    expression = f"({argument}options: HttpOptions = {{}}): Promise<{result}> => ctx.http(operations[{json.dumps('http:' + source)}], {payload}, options)"
    names = source.split(".")
    if len(names) == 1:
        names.insert(0, (op.get("tags") or ["http"])[0])
    return SdkOperation(
        path=tuple(identifier(n) for n in names),
        source="http:" + source,
        expression=expression,
        descriptor=descriptor,
    )


def _responses(
    types: SchemaTypes, operation: dict[str, Any], method: str
) -> tuple[list[str], dict[str, dict[str, str]]]:
    variants = []
    statuses: dict[str, dict[str, str]] = {}
    for status, value in operation.get("responses", {}).items():
        if status == "3XX":
            variants.append("void")
        if status in {"301", "302", "303", "307", "308", "3XX"}:
            variants.append("Response")
            statuses[status] = {}
            continue
        if not re.fullmatch(r"2(?:[0-9]{2}|XX)|304|default", status):
            continue
        content = types.resolve(value).get("content", {})
        media = {}
        if method == "head" or status in {"204", "205", "304"} or not content:
            variants.append("void")
        else:
            for name, entry in content.items():
                kind = _media_kind(name)
                normalized = name.partition(";")[0].strip().lower()
                if normalized in media:
                    raise ValueError(f"Ambiguous response media type: {name}")
                media[normalized] = kind
                if kind == "json":
                    variants.append(types.expression(entry.get("schema", {})))
                elif kind == "text":
                    variants.append("string")
                else:
                    variants.append("Blob")
        statuses[status] = media
    if ("2XX" in statuses or "default" in statuses) and not {
        "204",
        "205",
    } <= statuses.keys():
        variants.append("void")
    return variants, statuses


def _parameters(
    types: SchemaTypes, item: dict[str, Any], op: dict[str, Any], *, path: str
) -> tuple[list[str], list[dict[str, Any]], bool]:
    merged = {}
    for layer in (item, op):
        local = {}
        for raw in layer.get("parameters", []):
            parameter = types.resolve(raw)
            location, wire = parameter["in"], parameter["name"]
            identity = (location, wire.lower() if location == "header" else wire)
            if identity in local:
                raise ValueError(f"Duplicate {location} parameter {wire!r}")
            local[identity] = parameter
        merged.update(local)
    markers = set(re.findall(r"\{([^{}]+)\}", path))
    if markers != {wire for loc, wire in merged if loc == "path"}:
        raise ValueError("Path placeholders and declared path parameters differ")
    fields: dict[str, list[str]] = {"path": [], "query": [], "header": []}
    needed = set()
    parameters: list[dict[str, Any]] = []
    for (loc, _), p in merged.items():
        wire = p["name"]
        if loc == "cookie":
            continue  # Browsers manage cookies via Fetch credentials.
        if loc not in fields:
            raise ValueError(f"Unsupported parameter location: {loc}")
        schema = p.get("schema")
        if "content" in p:
            content = p["content"]
            if (
                schema is not None
                or len(content) != 1
                or _media_kind(next(iter(content))) != "json"
                or "style" in p
                or "explode" in p
            ):
                raise ValueError(
                    f"Unsupported content serialization of {loc} parameter {wire!r}"
                )
            schema = next(iter(content.values())).get("schema", {})
        if schema is None:
            raise ValueError(
                f"Expected schema or JSON content for {loc} parameter {wire!r}"
            )
        default_style = "form" if loc == "query" else "simple"
        style = p.get("style", default_style)
        if style not in {
            "path": {"simple", "label", "matrix"},
            "header": {"simple"},
            "query": {"form", "deepObject", "spaceDelimited", "pipeDelimited"},
        }[loc] or p.get("allowReserved"):
            raise ValueError(f"Unsupported serialization of {loc} parameter {wire!r}")
        explode = p.get("explode", style == "form")
        if (style == "deepObject" and not explode) or (
            style in {"pipeDelimited", "spaceDelimited"} and explode
        ):
            raise ValueError(
                f"Unsupported explode={explode} for {style} parameter {wire!r}"
            )
        if loc == "path" and not p.get("required"):
            raise ValueError(f"Path parameter {wire} must be required")
        key = identifier(wire) if loc == "path" else wire
        if loc == "path" and key in {"headers", "query", "body", "contentType"}:
            raise ValueError(f"Path input {key} collides with request options")
        if any(v["location"] == loc and v["key"] == key for v in parameters):
            raise ValueError(f"Duplicate parameter input {key}")
        required = bool(p.get("required"))
        if required:
            needed.add(loc)
        fields[loc].append(
            f"{json.dumps(key)}{'' if required else '?'}: {types.expression(schema, use='input')}"
        )
        parameters.append(
            {
                "name": wire,
                "key": key,
                "location": loc,
                "json": "content" in p,
                "style": style,
                "explode": explode,
                "required": required,
            }
        )
    inputs = fields["path"]
    for loc, group in (("query", "query"), ("header", "headers")):
        if fields[loc]:
            inputs.append(
                f"{group}{'' if loc in needed else '?'}: {{ {'; '.join(fields[loc])} }}"
            )
    return inputs, parameters, bool(needed)


def _body(types: SchemaTypes, request: dict[str, Any]) -> tuple[str, dict[str, str]]:
    if not request:
        return "", {}
    content = request.get("content", {})
    if not content:
        raise ValueError("Empty requestBody.content")
    media = {}
    choices = []
    for name, entry in content.items():
        kind = _media_kind(name)
        if "*" in name or entry.get("encoding"):
            raise ValueError(f"Unsupported request media or custom encoding: {name}")
        media[name] = kind
        schema = entry.get("schema", {})
        if kind == "multipart":
            shape = types.expression(schema, use="form")
        elif kind in {"json", "form"}:
            shape = types.expression(schema, use="input")
        elif kind == "text":
            shape = "string"
        else:
            shape = "Blob | ArrayBuffer | Uint8Array<ArrayBuffer>"
        choices.append(f"{{ contentType: {json.dumps(name)}; value: {shape} }}")
    if len(choices) > 1:
        shape = " | ".join(choices)
    return f"body{'' if request.get('required') else '?'}: {shape}", media


def _media_kind(value: str) -> str:
    media = value.partition(";")[0].strip().lower()
    if media == "application/json" or media.endswith("+json"):
        return "json"
    if media == "application/x-www-form-urlencoded":
        return "form"
    if media == "multipart/form-data":
        return "multipart"
    if (
        media.startswith("text/")
        or media in {"application/xml", "application/javascript"}
        or media.endswith("+xml")
    ):
        return "text"
    return "binary"
