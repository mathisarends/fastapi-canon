from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from fastapi_canon.errors import ErrorConfigurationError

from .contracts import (
    ERRORS_EXTENSION,
    HTTP_STATUSES_EXTENSION,
    AnyError,
    ErrorCatalog,
)
from .schemas import (
    PROBLEM_MEDIA_TYPE,
    add_problem_component,
    http_component_name,
    http_problem_schema,
    thaw,
)
from .types import OpenAPIResponse, OpenAPIResponses, http_problem_title

if TYPE_CHECKING:
    from fastapi_canon.response import CanonResponse


def add_body_limit_response(
    path: str,
    responses: dict[str, Any],
    components: dict[str, Any],
    *,
    registry: ErrorCatalog,
    declared: tuple[tuple[AnyError, ...], tuple[int, ...]],
) -> None:
    status = 413
    existing = responses.get(str(status))
    replaceable = existing is None or _replaceable(existing, status)
    declared_media = (existing or {}).get("content", {}).get(PROBLEM_MEDIA_TYPE, {})
    if not replaceable and "schema" in declared_media:
        return
    component = http_component_name(status)
    add_problem_component(components, component, http_problem_schema(status))
    if replaceable:
        compose_inherited_responses(
            path, responses, registry, shared=((), (status,)), local=declared
        )
    else:
        add_builtin_response(
            components,
            responses,
            status,
            code=f"http_{status}",
            component=component,
            title=http_problem_title(status),
        )


def compose_inherited_responses(
    path: str,
    responses: dict[str, Any],
    registry: ErrorCatalog,
    *,
    shared: tuple[tuple[AnyError, ...], tuple[int, ...]],
    local: tuple[tuple[AnyError, ...], tuple[int, ...]],
) -> None:
    errors = tuple({id(error): error for error in (*shared[0], *local[0])}.values())
    generated = compile_responses(
        registry, errors, http_statuses=tuple(dict.fromkeys((*shared[1], *local[1])))
    )
    for status in dict.fromkeys((*(error.status for error in shared[0]), *shared[1])):
        key = str(status)
        existing = responses.get(key)
        if existing is not None and not _replaceable(existing, status):
            msg = (
                f"route {path!r} inherits response status {status} from an "
                "including router, which conflicts with a FastAPI responses "
                "declaration"
            )
            raise ErrorConfigurationError(msg)
        responses[key] = generated[status]


def compile_responses(
    registry: ErrorCatalog,
    errors: Sequence[AnyError],
    *,
    http_statuses: Sequence[int] = (),
    success: CanonResponse | None = None,
) -> OpenAPIResponses:
    grouped: dict[int, list[AnyError]] = {}
    for error in errors:
        if not registry.contains(error):
            msg = f"error {error.code!r} does not belong to this catalog"
            raise ErrorConfigurationError(msg)
        grouped.setdefault(error.status, []).append(error)

    seen_http_statuses: set[int] = set()
    for index, status in enumerate(http_statuses):
        if (
            not isinstance(status, int)
            or isinstance(status, bool)
            or not 400 <= status <= 599
        ):
            msg = f"http_statuses[{index}] must be between 400 and 599"
            raise ErrorConfigurationError(msg)
        if status in seen_http_statuses:
            msg = f"http_statuses[{index}] duplicates status {status}"
            raise ErrorConfigurationError(msg)
        conflicting_error = next(
            (
                error
                for error in grouped.get(status, ())
                if error.code == f"http_{status}"
            ),
            None,
        )
        if conflicting_error is not None:
            msg = (
                f"generic HTTP status {status} conflicts with domain error code "
                f"{conflicting_error.code!r}"
            )
            raise ErrorConfigurationError(msg)
        seen_http_statuses.add(status)

    statuses = dict.fromkeys((*grouped, *http_statuses))
    result: OpenAPIResponses = {
        status: response_for_contracts(
            grouped.get(status, ()),
            http_status=status if status in seen_http_statuses else None,
        )
        for status in statuses
    }
    if success is not None:
        if success.status in result:
            msg = f"success response conflicts with error status {success.status}"
            raise ErrorConfigurationError(msg)
        return {**success.responses(), **result}
    return result


def response_for_contracts(
    errors: Sequence[AnyError], *, http_status: int | None
) -> OpenAPIResponse:
    references = [
        f"#/components/schemas/{error.effective_schema_name}" for error in errors
    ]
    titles = [error.title for error in errors]
    codes = [error.code for error in errors]
    if http_status is not None:
        references.append(f"#/components/schemas/{http_component_name(http_status)}")
        titles.append(http_problem_title(http_status))
        codes.append(f"http_{http_status}")

    if len(references) == 1:
        schema: dict[str, Any] = {"$ref": references[0]}
        description = errors[0].description or errors[0].title if errors else titles[0]
    else:
        schema = {
            "oneOf": [{"$ref": reference} for reference in references],
            "discriminator": {
                "propertyName": "code",
                "mapping": dict(zip(codes, references, strict=True)),
            },
        }
        description = "Possible problems: " + ", ".join(titles)

    response: OpenAPIResponse = {
        "description": description,
        "content": {PROBLEM_MEDIA_TYPE: {"schema": schema}},
    }
    if errors:
        response[ERRORS_EXTENSION] = [str(id(error)) for error in errors]
    if http_status is not None:
        response[HTTP_STATUSES_EXTENSION] = [http_status]
    headers: dict[str, Any] = {}
    for error in errors:
        for name, definition in (error.openapi_headers or {}).items():
            existing = next(
                (known for known in headers if known.lower() == name.lower()), None
            )
            candidate = thaw(definition)
            if existing is not None and headers[existing] != candidate:
                msg = f"conflicting OpenAPI header {name!r} for status {error.status}"
                raise ErrorConfigurationError(msg)
            headers[name] = candidate
    if headers:
        response["headers"] = headers
    return response


def retain_success_content(response: dict[str, Any], media_type: object) -> None:
    if media_type is None or media_type == "":
        response.pop("content", None)
        return
    if not isinstance(media_type, str):
        msg = "compiled success response contains invalid media type metadata"
        raise ErrorConfigurationError(msg)
    content = response.get("content")
    if not isinstance(content, dict) or media_type not in content:
        msg = f"compiled success response is missing media type {media_type!r}"
        raise ErrorConfigurationError(msg)
    response["content"] = {media_type: content[media_type]}


def identify_problem_types(
    path: str, response: dict[str, Any], components: dict[str, Any]
) -> None:
    schema = response["content"][PROBLEM_MEDIA_TYPE]["schema"]
    variants = schema.get("oneOf")
    if not isinstance(variants, list):
        return
    mapping: dict[str, str] = {}
    for variant in variants:
        reference = variant["$ref"]
        component = components[reference.removeprefix("#/components/schemas/")]
        type_uri = component["properties"]["type"]["const"]
        if type_uri in mapping:
            raise ErrorConfigurationError(
                f"route {path!r} has ambiguous problem type {type_uri!r}"
            )
        mapping[type_uri] = reference
    schema["discriminator"] = {"propertyName": "type", "mapping": mapping}


def replace_default_validation_response(responses: dict[str, Any]) -> bool:
    response = responses.get("422")
    if not isinstance(response, dict) or not is_default_validation_response(response):
        return False
    content = response["content"]
    content.pop("application/json")
    content[PROBLEM_MEDIA_TYPE] = {
        "schema": {"$ref": "#/components/schemas/RequestValidationProblem"}
    }
    response["description"] = "Request validation failed"
    return True


def drop_unreferenced_validation_schemas(document: dict[str, Any]) -> None:
    schemas = document["components"]["schemas"]
    for name in ("HTTPValidationError", "ValidationError"):
        reference = f"#/components/schemas/{name}"
        if name in schemas and not _references(document, reference, schemas[name]):
            del schemas[name]


def is_default_validation_response(response: Any) -> bool:
    if not isinstance(response, dict):
        return False
    content = response.get("content")
    if not isinstance(content, dict):
        return False
    application_json = content.get("application/json")
    if not isinstance(application_json, dict):
        return False
    schema = application_json.get("schema")
    return schema == {"$ref": "#/components/schemas/HTTPValidationError"}


def add_builtin_response(
    components: dict[str, Any],
    responses: dict[str, Any],
    status: int,
    *,
    code: str,
    component: str,
    title: str,
) -> None:
    reference = f"#/components/schemas/{component}"
    response = responses.setdefault(str(status), {"description": title})
    if "$ref" in response:
        return
    content = response.setdefault("content", {})
    problem = content.setdefault(PROBLEM_MEDIA_TYPE, {})
    schema = problem.setdefault("schema", {"$ref": reference})
    if schema == {"$ref": reference}:
        return
    discriminator = schema.get("discriminator", {})
    mapping = discriminator.get("mapping", {})
    if "$ref" in schema:
        existing_reference = schema["$ref"]
        existing_component = components.get(existing_reference.rsplit("/", 1)[-1], {})
        existing_code = (
            existing_component.get("properties", {}).get("code", {}).get("const")
        )
        if not isinstance(existing_code, str):
            return
        if existing_code == code:
            raise ErrorConfigurationError(
                f"problem code {code!r} conflicts with normalization"
            )
        problem["schema"] = {
            "oneOf": [{"$ref": existing_reference}, {"$ref": reference}],
            "discriminator": {
                "propertyName": "code",
                "mapping": {existing_code: existing_reference, code: reference},
            },
        }
    elif "oneOf" in schema and mapping:
        if code in mapping:
            if mapping[code] != reference:
                raise ErrorConfigurationError(
                    f"problem code {code!r} conflicts with normalization"
                )
            return
        property_name = discriminator["propertyName"]
        identity = components[component]["properties"][property_name]["const"]
        schema["oneOf"].append({"$ref": reference})
        mapping[identity] = reference


def _replaceable(response: OpenAPIResponse, status: int) -> bool:
    if ERRORS_EXTENSION in response or HTTP_STATUSES_EXTENSION in response:
        return True
    return status == 422 and is_default_validation_response(response)


def _references(node: object, reference: str, ignored: object) -> bool:
    if node is ignored:
        return False
    match node:
        case dict():
            return node.get("$ref") == reference or any(
                _references(value, reference, ignored) for value in node.values()
            )
        case list():
            return any(_references(value, reference, ignored) for value in node)
        case _:
            return False
