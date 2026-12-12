import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from fastapi_canon.codegen.schema_emitter import property_name
from fastapi_canon.codegen.typescript_layout import BODY_INDENT, Code, call
from fastapi_canon.codegen.typescript_schema import SchemaTypes
from fastapi_canon.integrations.sse.codegen.names import identifier
from fastapi_canon.integrations.sse.codegen.openapi import is_event_stream, resolve_ref

_METHODS = frozenset(
    {"get", "head", "post", "put", "patch", "delete", "options", "trace"}
)
_REDIRECTS = frozenset({"301", "302", "303", "307", "308"})
_JSON = "application/json"
# These describe failures, which reach callers as HttpError or ProblemError.
_FAILURE_RANGES = frozenset({"4XX", "5XX"})


@dataclass(frozen=True, slots=True, kw_only=True)
class Argument:
    """One method parameter, with a wrapped form for a line that grows too long."""

    text: str
    wrapped: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class SdkOperation:
    path: tuple[str, ...]
    source: str
    arguments: tuple[Argument, ...]
    returns: str
    # Statements of the class method, laid out for BODY_INDENT.
    body: tuple[str, ...]
    # Runtime modules the method names: models, http, sse, rpc, rtc, observe.
    imports: frozenset[str]
    doc: str = ""
    # The client path of the namespace whose dedicated connection runs it.
    session: tuple[str, ...] | None = None


def operation_doc(*parts: str | None, deprecated: bool = False) -> str:
    """Join the distinct non-empty parts of an operation's documentation."""
    lines = list(dict.fromkeys(part.strip() for part in parts if part and part.strip()))
    if deprecated:
        lines.append("@deprecated")
    return "\n\n".join(lines)


def http_operations(types: SchemaTypes) -> Iterator[SdkOperation]:
    for endpoint in _http_endpoints(types.document):
        try:
            yield _operation(types, endpoint)
        except ValueError as error:
            raise ValueError(
                f"{endpoint.method.upper()} {endpoint.path}: {error}"
            ) from error


@dataclass(frozen=True, slots=True, kw_only=True)
class _HttpEndpoint:
    path: str
    method: str
    operation: Mapping[str, Any]
    parameters: tuple[dict[str, Any], ...]
    request: Mapping[str, Any]
    responses: Mapping[str, dict[str, Any]]


def _http_endpoints(document: dict[str, Any]) -> Iterator[_HttpEndpoint]:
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


def _endpoint(
    document: dict[str, Any],
    item: dict[str, Any],
    op: dict[str, Any],
    *,
    path: str,
    method: str,
) -> _HttpEndpoint | None:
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
    request = resolve_ref(document, op.get("requestBody", {}))
    parameters = _parameters(document, item, op, path=path, body=bool(request))
    if not op.get("responses"):
        raise ValueError("Declare at least one HTTP response")
    source = op.get("operationId")
    if not isinstance(source, str) or not source:
        raise ValueError("Expected a non-empty operationId")
    return _HttpEndpoint(
        path=path,
        method=method,
        operation=op,
        parameters=parameters,
        request=request,
        responses=_responses(document, op, method),
    )


def _operation(types: SchemaTypes, endpoint: _HttpEndpoint) -> SdkOperation:
    path, method, op = endpoint.path, endpoint.method, endpoint.operation
    request, parameters = endpoint.request, endpoint.parameters
    source = op["operationId"]
    if method == "trace":
        raise ValueError("Fetch does not support TRACE")
    referenced = types.references
    result_types, responses = _response_types(types, endpoint.responses)
    inputs = []
    required = False
    for p in parameters:
        wire, schema = p["name"], p["schema"]
        required |= bool(p.get("required"))
        inputs.append(
            f"{property_name(wire)}{'' if p.get('required') else '?'}: {types.expression(schema, use='input')}"
        )
    if request and method in {"get", "head"}:
        raise ValueError("Fetch cannot send a body with GET or HEAD")
    body, media = _body(types, request)
    if body:
        inputs.append(body)
        required |= bool(request.get("required"))
    # Only what differs from the runtime's JSON defaults joins the caller's options.
    parts: dict[Any, Any] = {}
    for location in ("query", "header"):
        if values := {
            p["name"]: Code(text=_input(p["name"]))
            for p in parameters
            if p["in"] == location
        }:
            parts[location] = values
    if media:
        parts["body"] = Code(text=_input("body"))
        if len(media) > 1:
            parts["contentType"] = list(media)
        elif _JSON not in media:
            parts["contentType"] = next(iter(media))
    accept = ", ".join(dict.fromkeys(name for c in responses.values() for name in c))
    if accept and accept != _JSON:
        parts["accept"] = accept
    if _REDIRECTS & responses.keys():
        parts["redirect"] = "manual"
    target = _path_expression(path)
    options = {Code(text="...options"): None, **parts} if parts else "options"
    arguments = (_input_argument(inputs, required=required),) if inputs else ()
    result = " | ".join(dict.fromkeys(result_types)) or "never"
    names = source.split(".")
    if len(names) == 1:
        names.insert(0, (op.get("tags") or ["http"])[0])
    imports = {"http", "path"} if target.startswith("path`") else {"http"}
    if types.references != referenced:
        imports.add("models")
    return SdkOperation(
        path=tuple(identifier(n) for n in names),
        source="http:" + source,
        arguments=(*arguments, Argument(text="options?: HttpOptions")),
        returns=f"Promise<{result}>",
        body=(call(f"return this.http.{method}", [target, options], BODY_INDENT),),
        imports=frozenset(imports),
        doc=operation_doc(
            op.get("summary"),
            op.get("description"),
            f"HTTP {method.upper()} {path}",
            deprecated=op.get("deprecated") is True,
        ),
    )


def _input_argument(fields: list[str], *, required: bool) -> Argument:
    """Return the input object that carries an HTTP method's fields."""
    default = "" if required else " = {}"
    return Argument(
        text=f"input: {{ {'; '.join(fields)} }}{default}",
        wrapped=("input: {", *(f"  {field};" for field in fields), "}" + default),
    )


def _input(wire: str) -> str:
    """Read a field of the method's input object by its wire name."""
    if re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", wire):
        return "input." + wire
    return f"input[{json.dumps(wire)}]"


def _path_expression(path: str) -> str:
    """Return the path, as a template that encodes its parameters if it has any."""
    parts = re.split(r"\{([^{}]+)\}", path)
    if len(parts) == 1:
        return json.dumps(path)
    text = "".join(
        "${" + _input(part) + "}"
        if index % 2
        else part.replace("`", "\\`").replace("${", "\\${")
        for index, part in enumerate(parts)
    )
    return f"path`{text}`"


def _responses(
    document: dict[str, Any], operation: dict[str, Any], method: str
) -> dict[str, dict[str, Any]]:
    statuses: dict[str, dict[str, Any]] = {}
    for status, value in operation.get("responses", {}).items():
        if status in _REDIRECTS:
            statuses[status] = {}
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
        statuses[status] = (
            {} if method == "head" or status in {"204", "205", "304"} else content
        )
    return statuses


def _response_types(
    types: SchemaTypes, contents: Mapping[str, dict[str, Any]]
) -> tuple[list[str], dict[str, dict[str, str]]]:
    variants = []
    statuses: dict[str, dict[str, str]] = {}
    for status, content in contents.items():
        media = {}
        if status in _REDIRECTS:
            variants.append("Response")
        elif not content:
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
    return variants, statuses


def _parameters(
    document: dict[str, Any],
    item: dict[str, Any],
    op: dict[str, Any],
    *,
    path: str,
    body: bool,
) -> tuple[dict[str, Any], ...]:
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
    parameters: list[dict[str, Any]] = []
    owners: dict[str, str] = {"body": "the request body"} if body else {}
    for (loc, _), p in merged.items():
        wire = p["name"]
        if loc == "cookie":
            continue  # Browsers manage cookies via Fetch credentials.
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
        if loc == "path" and not p.get("required"):
            raise ValueError(f"Path parameter {wire} must be required")
        # One flat input object carries every parameter, as in the stream client.
        if wire in owners:
            raise ValueError(
                f"Input {wire!r} names both {owners[wire]} and a {loc} parameter"
            )
        owners[wire] = f"a {loc} parameter"
        parameters.append(p)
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


def _body(types: SchemaTypes, request: Mapping[str, Any]) -> tuple[str, dict[str, str]]:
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
