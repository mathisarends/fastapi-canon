from collections.abc import Iterator
from itertools import chain
from urllib.parse import unquote

from .errors import UnsupportedContractError
from .http_contract import HTTP_METHODS, success_media
from .models import SdkModels
from .openapi import Document, http_problem_schemas, is_event_stream, resolve_ref


def operation_problems(
    documents: Document, models: SdkModels
) -> dict[str, tuple[str, ...]]:
    result = {}
    http = documents["openapi"]
    for raw in http.get("paths", {}).values():
        for method, operation in resolve_ref(http, raw).items():
            if method not in HTTP_METHODS or "operationId" not in operation:
                continue
            stream = any(map(is_event_stream, success_media(http, operation)))
            source = ("sse:" if stream else "http:") + operation["operationId"]
            variants = _http_variants(http, operation, stream=stream)
            result[source] = tuple(sorted(set(variants)))
    rpc = documents.get("openrpc", {})
    for method in chain(rpc.get("methods", ()), rpc.get("x-canon-streams", ())):
        names = sorted(set(_rpc_variants(rpc, method)))
        result["websocket:" + method["name"]] = tuple(
            models.websocket[name] for name in names
        )
    return result


def rejects_inputs(document: Document, operation: Document) -> bool:
    response = resolve_ref(document, operation.get("responses", {}).get("422", {}))
    for media, entry in response.get("content", {}).items():
        for _, schema in http_problem_schemas(document, media, entry.get("schema", {})):
            properties = resolve_ref(document, schema).get("properties", {})
            if properties.get("code", {}).get("const") == "validation_error":
                return True
    return False


def _http_variants(
    document: Document, operation: Document, *, stream: bool
) -> Iterator[str]:
    for status, raw in operation.get("responses", {}).items():
        if not status.startswith(("4", "5")):
            continue
        for media, entry in resolve_ref(document, raw).get("content", {}).items():
            for _, schema in http_problem_schemas(
                document, media, entry.get("schema", {})
            ):
                yield from _model(document, schema)
    if stream:
        for variant in operation.get("x-canon-stream", {}).get("problems", ()):
            yield from _model(document, variant)


def _rpc_variants(document: Document, method: Document) -> Iterator[str]:
    for error in method.get("errors", ()):
        variant = error["x-canon-problem-schema"]
        properties = resolve_ref(document, variant).get("properties", {})
        if (
            properties.get("type", {}).get("const") != error["x-canon-problem-type"]
            or properties.get("code", {}).get("const") != error["x-canon-code"]
        ):
            raise UnsupportedContractError(
                f"Conflicting problem identity for WebSocket {method['name']}"
            )
        yield from _model(document, variant)


def _model(document: Document, variant: Document) -> Iterator[str]:
    schema = resolve_ref(document, variant)
    if schema.get("x-canon-problem") is not True:
        return
    properties = schema.get("properties", {})
    code = properties.get("code", {}).get("const")
    if not isinstance(code, str) or code in {"validation_error", "internal_error"}:
        return
    ref = variant.get("$ref", "")
    if not ref.startswith("#/components/schemas/"):
        raise UnsupportedContractError(f"Expected a component for problem {code}")
    yield unquote(ref.split("/", 3)[3]).replace("~1", "/").replace("~0", "~")
