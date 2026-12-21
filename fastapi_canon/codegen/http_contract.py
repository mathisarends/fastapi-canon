import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, TypedDict

from pydantic import JsonValue

from fastapi_canon.codegen.schema_emitter import property_name
from fastapi_canon.codegen.typescript_layout import BODY_INDENT, Code, call
from fastapi_canon.codegen.typescript_schema import SchemaTypes
from fastapi_canon.sse.codegen.names import client_path, identifier
from fastapi_canon.sse.codegen.openapi import is_event_stream, resolve_ref

_METHODS = frozenset(
    {"get", "head", "post", "put", "patch", "delete", "options", "trace"}
)
_REDIRECTS = frozenset({"301", "302", "303", "307", "308"})
_JSON = "application/json"
_FAILURE_RANGES = frozenset({"4XX", "5XX"})


@dataclass(frozen=True, slots=True, kw_only=True)
class Argument:
    text: str
    wrapped: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class SdkOperation:
    path: tuple[str, ...]
    source: str
    arguments: tuple[Argument, ...]
    returns: str
    body: tuple[str, ...]
    imports: frozenset[str]
    doc: str = ""
    session: tuple[str, ...] | None = None


def operation_doc(*parts: str | None, deprecated: bool = False) -> str:
    lines = list(dict.fromkeys(part.strip() for part in parts if part and part.strip()))
    if deprecated:
        lines.append("@deprecated")
    return "\n\n".join(lines)


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpParameter:
    name: str
    location: str
    required: bool
    schema: Mapping[str, JsonValue]


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpContent:
    name: str
    media: str
    kind: str
    schema: Mapping[str, JsonValue]


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpRequest:
    required: bool
    contents: tuple[HttpContent, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpEndpoint:
    path: str
    method: str
    source: str
    tags: tuple[str, ...]
    summary: str | None
    description: str | None
    deprecated: bool
    parameters: tuple[HttpParameter, ...]
    request: HttpRequest | None
    responses: Mapping[str, tuple[HttpContent, ...]]
    failures: tuple[dict[str, JsonValue], ...]


def http_operations(types: SchemaTypes) -> Iterator[SdkOperation]:
    for endpoint in http_endpoints(types.document):
        try:
            yield _operation(types, endpoint)
        except ValueError as error:
            raise ValueError(
                f"{endpoint.method.upper()} {endpoint.path}: {error}"
            ) from error


def http_endpoints(document: dict[str, Any]) -> Iterator[HttpEndpoint]:
    for path, raw_item in document.get("paths", {}).items():
        if (
            not path.startswith("/")
            or re.search(r"[?#\\\x00-\x20]", path)
            or any(p in {".", ".."} for p in path.split("/"))
        ):
            raise ValueError(f"Invalid HTTP contract path: {path!r}")
        item = resolve_ref(document, raw_item)
        for method, operation in item.items():
            if method not in _METHODS:
                continue
            try:
                result = _endpoint(document, item, operation, path=path, method=method)
            except ValueError as error:
                raise ValueError(f"{method.upper()} {path}: {error}") from error
            if result is not None:
                yield result


class _HttpOperation(TypedDict, total=False):
    operationId: str
    tags: list[str]
    summary: str
    description: str
    deprecated: bool
    parameters: list[dict[str, JsonValue]]
    requestBody: dict[str, JsonValue]
    responses: dict[str, dict[str, JsonValue]]


def _endpoint(
    document: dict[str, Any],
    item: dict[str, Any],
    op: _HttpOperation,
    *,
    path: str,
    method: str,
) -> HttpEndpoint | None:
    success_media = [
        name
        for status, response in op.get("responses", {}).items()
        if status.startswith("2")
        for name in resolve_ref(document, response).get("content", {})
    ]
    if any(is_event_stream(name) for name in success_media):
        if len(success_media) != 1:
            raise ValueError(
                "Mixed SSE and ordinary HTTP success representations need separate operations"
            )
        return None
    request = _request(resolve_ref(document, op.get("requestBody", {})))
    parameters = _parameters(document, item, op, path=path, body=request is not None)
    if not op.get("responses"):
        raise ValueError("Declare at least one HTTP response")
    source = op.get("operationId")
    if not isinstance(source, str) or not source:
        raise ValueError("Expected a non-empty operationId")
    return HttpEndpoint(
        path=path,
        method=method,
        source=source,
        tags=tuple(op.get("tags") or ["http"]),
        summary=op.get("summary"),
        description=op.get("description"),
        deprecated=op.get("deprecated") is True,
        parameters=parameters,
        request=request,
        responses=_responses(document, op, method),
        failures=tuple(
            response
            for status, response in op["responses"].items()
            if status.startswith(("4", "5"))
        ),
    )


def _request(request: dict[str, Any]) -> HttpRequest | None:
    if not request:
        return None
    content = request.get("content", {})
    for name, entry in content.items():
        if "*" in name or entry.get("encoding"):
            raise ValueError(f"Unsupported request media or custom encoding: {name}")
    return HttpRequest(
        required=bool(request.get("required")), contents=_contents(content)
    )


def _responses(
    document: dict[str, Any], operation: _HttpOperation, method: str
) -> dict[str, tuple[HttpContent, ...]]:
    statuses: dict[str, tuple[HttpContent, ...]] = {}
    for status, value in operation.get("responses", {}).items():
        if status in _REDIRECTS:
            statuses[status] = ()
            continue
        if status in _FAILURE_RANGES:
            continue
        if not re.fullmatch(r"[2-5][0-9]{2}", status) or (
            status.startswith("3") and status != "304"
        ):
            raise ValueError(
                f"Unsupported response status {status!r} in the Canon HTTP profile"
            )
        if not status.startswith("2") and status != "304":
            continue
        content = resolve_ref(document, value).get("content", {})
        empty = method == "head" or status in {"204", "205", "304"}
        statuses[status] = () if empty else _contents(content)
    return statuses


def _contents(content: dict[str, Any]) -> tuple[HttpContent, ...]:
    contents = []
    for name, entry in content.items():
        media = name.partition(";")[0].strip().lower()
        contents.append(
            HttpContent(
                name=name,
                media=media,
                kind=_media_kind(media),
                schema=entry.get("schema", {}),
            )
        )
    return tuple(contents)


def _media_kind(media: str) -> str:
    if media == _JSON or media.endswith("+json"):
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


def _operation(types: SchemaTypes, endpoint: HttpEndpoint) -> SdkOperation:
    path, method, source = endpoint.path, endpoint.method, endpoint.source
    request, parameters = endpoint.request, endpoint.parameters
    if method == "trace":
        raise ValueError("Fetch does not support TRACE")
    referenced = types.references
    result_types, responses = _response_types(types, endpoint.responses)
    inputs = []
    required = False
    for p in parameters:
        required |= p.required
        inputs.append(
            f"{property_name(p.name)}{'' if p.required else '?'}: {types.expression(p.schema, use='input')}"
        )
    if request and method in {"get", "head"}:
        raise ValueError("Fetch cannot send a body with GET or HEAD")
    media: list[str] = []
    if request:
        inputs.append(_body(types, request))
        required |= request.required
        media = [content.name for content in request.contents]
    parts: dict[Any, Any] = {}
    for location in ("query", "header"):
        if values := {
            p.name: Code(text=input_expression(p.name))
            for p in parameters
            if p.location == location
        }:
            parts[location] = values
    if media:
        parts["body"] = Code(text=input_expression("body"))
        if len(media) > 1:
            parts["contentType"] = media
        elif _JSON not in media:
            parts["contentType"] = media[0]
    accept = ", ".join(dict.fromkeys(name for c in responses.values() for name in c))
    if accept and accept != _JSON:
        parts["accept"] = accept
    if _REDIRECTS & responses.keys():
        parts["redirect"] = "manual"
    target = path_expression(path)
    options = {Code(text="...options"): None, **parts} if parts else "options"
    arguments = (input_argument(inputs, required=required),) if inputs else ()
    result = " | ".join(dict.fromkeys(result_types)) or "never"
    group, member = client_path(source, endpoint.tags)
    imports = {"http", "path"} if target.startswith("path`") else {"http"}
    if types.references != referenced:
        imports.add("models")
    return SdkOperation(
        path=tuple(map(identifier, (*group, member))),
        source="http:" + source,
        arguments=(*arguments, Argument(text="options?: HttpOptions")),
        returns=f"Promise<{result}>",
        body=(call(f"return this.http.{method}", [target, options], BODY_INDENT),),
        imports=frozenset(imports),
        doc=operation_doc(
            endpoint.summary,
            endpoint.description,
            f"HTTP {method.upper()} {path}",
            deprecated=endpoint.deprecated,
        ),
    )


def input_argument(fields: list[str], *, required: bool) -> Argument:
    default = "" if required else " = {}"
    return Argument(
        text=f"input: {{ {'; '.join(fields)} }}{default}",
        wrapped=("input: {", *(f"  {field};" for field in fields), "}" + default),
    )


def path_expression(path: str) -> str:
    parts = re.split(r"\{([^{}]+)\}", path)
    if len(parts) == 1:
        return json.dumps(path)
    text = "".join(_template_part(index, part) for index, part in enumerate(parts))
    return f"path`{text}`"


def input_expression(wire: str) -> str:
    if re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", wire):
        return "input." + wire
    return f"input[{json.dumps(wire)}]"


def _template_part(index: int, part: str) -> str:
    if index % 2:
        return "${" + input_expression(part) + "}"
    return part.replace("`", "\\`").replace("${", "\\${")


def _response_types(
    types: SchemaTypes, responses: Mapping[str, tuple[HttpContent, ...]]
) -> tuple[list[str], dict[str, list[str]]]:
    variants = []
    statuses: dict[str, list[str]] = {}
    for status, contents in responses.items():
        media: list[str] = []
        if status in _REDIRECTS:
            variants.append("Response")
        elif not contents:
            variants.append("void")
        else:
            for content in contents:
                if content.media in media:
                    raise ValueError(f"Ambiguous response media type: {content.name}")
                media.append(content.media)
                if content.kind == "json":
                    variants.append(types.expression(content.schema))
                elif content.kind == "text":
                    variants.append("string")
                else:
                    variants.append("Blob")
        statuses[status] = media
    return variants, statuses


def _parameters(
    document: dict[str, Any],
    item: dict[str, Any],
    op: _HttpOperation,
    *,
    path: str,
    body: bool,
) -> tuple[HttpParameter, ...]:
    merged = {}
    for layer in (item, op):
        local = {}
        for raw in layer.get("parameters", []):
            parameter = resolve_ref(document, raw)
            location, wire = parameter["in"], parameter["name"]
            identity = (location, wire.lower() if location == "header" else wire)
            if identity in local:
                raise ValueError(f"Duplicate {location} parameter {wire!r}")
            local[identity] = parameter
        merged.update(local)
    markers = set(re.findall(r"\{([^{}]+)\}", path))
    if markers != {wire for loc, wire in merged if loc == "path"}:
        raise ValueError("Path placeholders and declared path parameters differ")
    parameters: list[HttpParameter] = []
    owners: dict[str, str] = {"body": "the request body"} if body else {}
    for (loc, _), p in merged.items():
        wire = p["name"]
        if loc == "cookie":
            continue
        if loc not in {"path", "query", "header"}:
            raise ValueError(f"Unsupported parameter location: {loc}")
        schema = p.get("schema")
        if schema is None or "content" in p:
            raise ValueError(f"Expected schema for {loc} parameter {wire!r}")
        style = "form" if loc == "query" else "simple"
        if (
            p.get("style", style) != style
            or p.get("explode", loc == "query") != (loc == "query")
            or p.get("allowReserved")
        ):
            raise ValueError(
                f"Unsupported serialization of {loc} parameter {wire!r} in the Canon HTTP profile"
            )
        required = bool(p.get("required"))
        if not _wire_parameter(
            document, schema, arrays=loc == "query", nullable=not required
        ):
            raise ValueError(f"Unsupported wire shape for {loc} parameter {wire!r}")
        if loc == "path" and not required:
            raise ValueError(f"Path parameter {wire} must be required")
        if wire in owners:
            raise ValueError(
                f"Input {wire!r} names both {owners[wire]} and a {loc} parameter"
            )
        owners[wire] = f"a {loc} parameter"
        parameters.append(
            HttpParameter(name=wire, location=loc, required=required, schema=schema)
        )
    return tuple(parameters)


def _wire_parameter(
    document: dict[str, Any],
    schema: Any,
    *,
    arrays: bool,
    nullable: bool,
    visited: frozenset[str] = frozenset(),
) -> bool:
    if not isinstance(schema, dict) or (schema.get("nullable") and not nullable):
        return False
    if "$ref" in schema:
        ref = schema["$ref"]
        if ref in visited:
            return False
        return _wire_parameter(
            document,
            resolve_ref(document, schema),
            arrays=arrays,
            nullable=nullable,
            visited=visited | {ref},
        )
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            return bool(schema[key]) and all(
                _wire_parameter(
                    document, item, arrays=arrays, nullable=nullable, visited=visited
                )
                for item in schema[key]
            )
    kind = schema.get("type")
    if isinstance(kind, list):
        return all(
            _wire_parameter(
                document,
                {**schema, "type": t},
                arrays=arrays,
                nullable=nullable,
                visited=visited,
            )
            for t in kind
        )
    if kind == "array":
        return arrays and _wire_parameter(
            document, schema.get("items"), arrays=False, nullable=False, visited=visited
        )
    if "const" in schema or "enum" in schema:
        return all(
            not isinstance(v, (list, dict)) and (v is not None or nullable)
            for v in schema.get("enum", [schema.get("const")])
        )
    return kind in ("string", "integer", "number", "boolean") or (
        kind == "null" and nullable
    )


def _body(types: SchemaTypes, request: HttpRequest) -> str:
    if not request.contents:
        raise ValueError("Empty requestBody.content")
    shapes = [(content, _body_shape(types, content)) for content in request.contents]
    if len(shapes) == 1:
        shape = shapes[0][1]
    else:
        shape = " | ".join(
            f"{{ contentType: {json.dumps(content.name)}; value: {value} }}"
            for content, value in shapes
        )
    return f"body{'' if request.required else '?'}: {shape}"


def _body_shape(types: SchemaTypes, content: HttpContent) -> str:
    match content.kind:
        case "multipart":
            return types.expression(content.schema, use="form")
        case "json" | "form":
            return types.expression(content.schema, use="input")
        case "text":
            return "string"
    return "Blob | ArrayBuffer | Uint8Array<ArrayBuffer>"
