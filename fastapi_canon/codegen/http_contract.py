import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, TypedDict

from pydantic import JsonValue

from fastapi_canon.errors import CanonError

from .errors import UnsupportedContractError, located
from .openapi import is_event_stream, resolve_ref

REDIRECTS = frozenset({"301", "302", "303", "307", "308"})
JSON_MEDIA = "application/json"
HTTP_METHODS = frozenset(
    {"get", "head", "post", "put", "patch", "delete", "options", "trace"}
)
_FAILURE_RANGES = frozenset({"4XX", "5XX"})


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
    summary: str | None
    description: str | None
    deprecated: bool
    idempotent: bool
    parameters: tuple[HttpParameter, ...]
    request: HttpRequest | None
    responses: Mapping[str, tuple[HttpContent, ...]]
    failures: tuple[dict[str, JsonValue], ...]


def http_endpoints(document: dict[str, Any]) -> Iterator[HttpEndpoint]:
    for path, raw_item in document.get("paths", {}).items():
        if (
            not path.startswith("/")
            or re.search(r"[?#\\\x00-\x20]", path)
            or any(p in {".", ".."} for p in path.split("/"))
        ):
            raise UnsupportedContractError(f"Invalid HTTP contract path: {path!r}")
        item = resolve_ref(document, raw_item)
        for method, operation in item.items():
            if method not in HTTP_METHODS:
                continue
            try:
                result = _endpoint(document, item, operation, path=path, method=method)
            except (CanonError, ValueError) as error:
                raise located(error, f"{method.upper()} {path}") from error
            if result is not None:
                yield result


def streams_events(document: dict[str, Any]) -> bool:
    for item in document.get("paths", {}).values():
        for operation in resolve_ref(document, item).values():
            if isinstance(operation, dict) and any(
                map(is_event_stream, success_media(document, operation))
            ):
                return True
    return False


def success_media(document: dict[str, Any], operation: Mapping[str, Any]) -> list[str]:
    media: list[str] = []
    for status, response in operation.get("responses", {}).items():
        if status.startswith("2"):
            media.extend(resolve_ref(document, response).get("content", {}))
    return media


class _HttpOperation(TypedDict, total=False):
    operationId: str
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
    successes = success_media(document, op)
    if any(map(is_event_stream, successes)):
        if len(successes) != 1:
            raise UnsupportedContractError(
                "Mixed SSE and ordinary HTTP success representations need "
                "separate operations"
            )
        return None
    request = _request(resolve_ref(document, op.get("requestBody", {})))
    parameters = _parameters(document, item, op, path=path, body=request is not None)
    if not op.get("responses"):
        raise UnsupportedContractError("Declare at least one HTTP response")
    source = op.get("operationId")
    if not isinstance(source, str) or not source:
        raise UnsupportedContractError("Expected a non-empty operationId")
    idempotent = op.get("x-canon-idempotent", False)
    if not isinstance(idempotent, bool):
        raise UnsupportedContractError("x-canon-idempotent must be a boolean")
    return HttpEndpoint(
        path=path,
        method=method,
        source=source,
        summary=op.get("summary"),
        description=op.get("description"),
        deprecated=op.get("deprecated") is True,
        idempotent=idempotent,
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
            raise UnsupportedContractError(
                f"Unsupported request media or custom encoding: {name}"
            )
    return HttpRequest(
        required=bool(request.get("required")), contents=_contents(content)
    )


def _responses(
    document: dict[str, Any], operation: _HttpOperation, method: str
) -> dict[str, tuple[HttpContent, ...]]:
    statuses: dict[str, tuple[HttpContent, ...]] = {}
    for status, value in operation.get("responses", {}).items():
        if status in REDIRECTS:
            statuses[status] = ()
            continue
        if status in _FAILURE_RANGES:
            continue
        if not re.fullmatch(r"[2-5][0-9]{2}", status) or (
            status.startswith("3") and status != "304"
        ):
            raise UnsupportedContractError(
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
    if media == JSON_MEDIA or media.endswith("+json"):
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


def _parameters(  # noqa: C901 -- one branch per parameter form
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
                raise UnsupportedContractError(
                    f"Duplicate {location} parameter {wire!r}"
                )
            local[identity] = parameter
        merged.update(local)
    markers = set(re.findall(r"\{([^{}]+)\}", path))
    if markers != {wire for loc, wire in merged if loc == "path"}:
        raise UnsupportedContractError(
            "Path placeholders and declared path parameters differ"
        )
    parameters: list[HttpParameter] = []
    owners: dict[str, str] = {"body": "the request body"} if body else {}
    for (loc, _), p in merged.items():
        wire = p["name"]
        if loc == "cookie":
            continue
        if loc not in {"path", "query", "header"}:
            raise UnsupportedContractError(f"Unsupported parameter location: {loc}")
        schema = p.get("schema")
        if schema is None or "content" in p:
            raise UnsupportedContractError(
                f"Expected schema for {loc} parameter {wire!r}"
            )
        style = "form" if loc == "query" else "simple"
        if (
            p.get("style", style) != style
            or p.get("explode", loc == "query") != (loc == "query")
            or p.get("allowReserved")
        ):
            raise UnsupportedContractError(
                f"Unsupported serialization of {loc} parameter {wire!r} in the "
                "Canon HTTP profile"
            )
        required = bool(p.get("required"))
        if not _wire_parameter(
            document, schema, arrays=loc == "query", nullable=not required
        ):
            raise UnsupportedContractError(
                f"Unsupported wire shape for {loc} parameter {wire!r}"
            )
        if loc == "path" and not required:
            raise UnsupportedContractError(f"Path parameter {wire} must be required")
        if wire in owners:
            raise UnsupportedContractError(
                f"Input {wire!r} names both {owners[wire]} and a {loc} parameter"
            )
        owners[wire] = f"a {loc} parameter"
        parameters.append(
            HttpParameter(name=wire, location=loc, required=required, schema=schema)
        )
    return tuple(parameters)


def _wire_parameter(  # noqa: PLR0911 -- one branch per parameter form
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
