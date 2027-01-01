import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from itertools import chain
from typing import Any, Literal, NamedTuple, Self

from fastapi_canon.codegen.errors import UnsupportedContractError, located
from fastapi_canon.codegen.http_contract import (
    JSON_MEDIA,
    REDIRECTS,
    HttpContent,
    HttpEndpoint,
    HttpRequest,
    http_endpoints,
)
from fastapi_canon.codegen.identifiers import (
    operation_path,
    typescript_fields,
    typescript_identifier as identifier,
)
from fastapi_canon.errors import CanonError

from .layout import BODY_INDENT, Argument, Code, call
from .schema import SchemaTypes

type QueryKind = Literal["query", "mutation"]


@dataclass(frozen=True, slots=True, kw_only=True)
class QueryCall:
    kind: QueryKind
    fields: tuple[str, ...] = ()
    required: bool = False
    models: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True, kw_only=True)
class SdkOperation:
    path: tuple[str, ...]
    source: str
    arguments: tuple[Argument, ...]
    returns: str
    body: tuple[str, ...]
    imports: frozenset[str]
    models: frozenset[str] = frozenset()
    problem_type: str = ""
    doc: str = ""
    session: tuple[str, ...] | None = None
    connection: str | None = None
    path_variables: Mapping[str, str] = field(default_factory=dict)
    url: Self | None = None
    download: bool = False
    query: QueryCall | None = None


def operation_doc(*parts: str | None, deprecated: bool = False) -> str:
    lines = list(dict.fromkeys(part.strip() for part in parts if part and part.strip()))
    if deprecated:
        lines.append("@deprecated")
    return "\n\n".join(lines)


def http_operations(types: SchemaTypes) -> Iterator[SdkOperation]:
    for endpoint in http_endpoints(types.document):
        try:
            yield _operation(types, endpoint)
        except (CanonError, ValueError) as error:
            raise located(
                error, f"{endpoint.method.upper()} {endpoint.path}"
            ) from error


def _operation(types: SchemaTypes, endpoint: HttpEndpoint) -> SdkOperation:  # noqa: C901 -- renders one file from top to bottom
    path, method, source = endpoint.path, endpoint.method, endpoint.source
    request, parameters = endpoint.request, endpoint.parameters
    if method == "trace":
        raise UnsupportedContractError("Fetch does not support TRACE")
    result_types, responses = _response_types(types, endpoint.responses)
    models = types.take_dependencies()
    fields = typescript_fields(
        [*(p.name for p in parameters), *(["body"] if request else [])], owner=source
    )
    inputs = []
    required = False
    for p in parameters:
        required |= p.required
        inputs.append(
            f"{fields[p.name]}{'' if p.required else '?'}: "
            f"{types.expression(p.schema, use='input')}"
        )
    if request and method in {"get", "head"}:
        raise UnsupportedContractError("Fetch cannot send a body with GET or HEAD")
    if request:
        inputs.append(_body(types, request))
        required |= request.required
    parts: dict[Any, Any] = {"operation": source, "responses": responses}
    for location in ("query", "header"):
        if values := {
            p.name: Code(text=input_expression(p.name))
            for p in parameters
            if p.location == location
        }:
            parts[location] = values
    if request:
        parts["body"] = Code(text=input_expression("body"))
        if content_type := _content_type(request):
            parts["contentType"] = content_type
    accept = ", ".join(dict.fromkeys(chain.from_iterable(responses.values())))
    if accept and accept != JSON_MEDIA:
        parts["accept"] = accept
    if REDIRECTS & responses.keys():
        parts["redirect"] = "manual"
    download = _is_download(endpoint.responses)
    if download:
        parts[Code(text="stream")] = None
    target = path_expression(path)
    options = {Code(text="...options"): None, **parts}
    arguments = (input_argument(inputs, required=required),) if inputs else ()
    member = operation_path(source)
    imports = {"download" if download else "http"}
    if target.startswith("path`"):
        imports.add("path")
    statement = call(
        f"return Resource.context(this).http.{method}",
        [target, options, "true"] if endpoint.idempotent else [target, options],
        BODY_INDENT,
    )
    result = _http_result(result_types, statement)
    input_models = types.take_dependencies()
    return SdkOperation(
        path=tuple(map(identifier, member)),
        source="http:" + source,
        arguments=(*arguments, Argument(text="options?: HttpOptions")),
        returns=f"Promise<{result.annotation}>",
        body=(result.statement,),
        imports=frozenset(imports),
        models=models | input_models,
        doc=operation_doc(
            endpoint.summary,
            endpoint.description,
            f"HTTP {method.upper()} {path}",
            deprecated=endpoint.deprecated,
        ),
        download=download,
        query=_query_call(
            endpoint,
            result_types,
            fields=tuple(inputs),
            required=required,
            models=input_models,
        ),
    )


def _query_call(
    endpoint: HttpEndpoint,
    results: list[str],
    *,
    fields: tuple[str, ...],
    required: bool,
    models: frozenset[str],
) -> QueryCall | None:
    contents = chain.from_iterable(endpoint.responses.values())
    if REDIRECTS & endpoint.responses.keys() or any(c.kind != "json" for c in contents):
        return None
    kind: QueryKind = "mutation"
    if endpoint.method == "get":
        if not results or "void" in results or set(results) == {"null"}:
            return None
        kind = "query"
    elif endpoint.method not in {"post", "put", "patch", "delete"}:
        return None
    return QueryCall(kind=kind, fields=fields, required=required, models=models)


def _is_download(responses: Mapping[str, tuple[HttpContent, ...]]) -> bool:
    return bool(responses) and all(
        contents and all(content.kind not in {"json", "text"} for content in contents)
        for contents in responses.values()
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
    return "input." + identifier(wire)


def _template_part(index: int, part: str) -> str:
    if index % 2:
        return "${" + input_expression(part) + "}"
    return part.replace("`", "\\`").replace("${", "\\${")


class _HttpResult(NamedTuple):
    annotation: str
    statement: str


def _http_result(variants: list[str], statement: str) -> _HttpResult:
    if "null" in variants and set(variants) <= {"null", "void"}:
        return _HttpResult(
            "void", statement.removesuffix(";") + ".then(() => undefined);"
        )
    return _HttpResult(" | ".join(dict.fromkeys(variants)) or "never", statement)


def _response_types(
    types: SchemaTypes, responses: Mapping[str, tuple[HttpContent, ...]]
) -> tuple[list[str], dict[str, list[str]]]:
    variants = []
    statuses: dict[str, list[str]] = {}
    for status, contents in responses.items():
        media: list[str] = []
        if status in REDIRECTS:
            variants.append("Response")
        elif not contents:
            variants.append("void")
        else:
            for content in contents:
                if content.media in media:
                    raise UnsupportedContractError(
                        f"Ambiguous response media type: {content.name}"
                    )
                media.append(content.media)
                if content.kind == "json":
                    variants.append(types.expression(content.schema))
                elif content.kind == "text":
                    variants.append("string")
                else:
                    variants.append("Blob")
        statuses[status] = media
    return variants, statuses


def _content_type(request: HttpRequest) -> str | list[str] | None:
    media = [content.name for content in request.contents]
    if len(media) > 1:
        return media
    return None if media == [JSON_MEDIA] else media[0]


def _body(types: SchemaTypes, request: HttpRequest) -> str:
    if not request.contents:
        raise UnsupportedContractError("Empty requestBody.content")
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
