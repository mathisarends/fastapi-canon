from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from fastapi import FastAPI
from pydantic import ValidationError
from starlette.routing import BaseRoute, Match, NoMatchFound
from starlette.types import Receive, Scope, Send

from fastapi_canon.error.contracts import (
    ERRORS_EXTENSION,
    HTTP_STATUSES_EXTENSION,
    INSTALLED_OPENAPI_STATE_KEY,
    SUCCESS_EXTENSION,
    AnyError,
    ErrorCatalog,
    contracts_from_responses,
    iter_operations,
)
from fastapi_canon.error.problem import Problem
from fastapi_canon.error.types import (
    JsonValue,
    OpenAPIResponse,
    OpenAPIResponses,
    http_problem_title,
)
from fastapi_canon.errors import ErrorConfigurationError

if TYPE_CHECKING:
    from starlette.datastructures import URLPath

    from fastapi_canon.response import CanonResponse

_PROBLEM_MEDIA_TYPE = "application/problem+json"
_MISSING = object()


class InheritedContract(BaseRoute):
    """Carry a router's declared errors to every operation it includes.

    FastAPI applies router-level ``callbacks`` to included operations, with both
    eager and lazy inclusion, and documents only ``APIRoute`` callbacks. Canon
    reads this marker when it compiles the OpenAPI document.
    """

    def __init__(
        self, errors: tuple[AnyError, ...], http_statuses: tuple[int, ...]
    ) -> None:
        self.errors = errors
        self.http_statuses = http_statuses
        self.include_in_schema = False

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        return Match.NONE, {}

    def url_path_for(self, name: str, /, **path_params: Any) -> URLPath:
        raise NoMatchFound(name, path_params)

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        raise RuntimeError("An inherited error contract is not an endpoint")


def inherited_contract(route: object) -> tuple[tuple[AnyError, ...], tuple[int, ...]]:
    """Return errors and HTTP statuses that enclosing routers declare."""
    markers = [
        callback
        for callback in getattr(route, "callbacks", None) or ()
        if isinstance(callback, InheritedContract)
    ]
    errors = {id(error): error for marker in markers for error in marker.errors}
    statuses = dict.fromkeys(
        status for marker in markers for status in marker.http_statuses
    )
    return tuple(errors.values()), tuple(statuses)


def install_openapi(
    registry: ErrorCatalog | None,
    app: FastAPI,
    *,
    include_validation_error: bool,
    include_http_exceptions: bool,
    include_internal_error: bool = False,
) -> None:
    installed = getattr(app.state, INSTALLED_OPENAPI_STATE_KEY, None)
    configuration = _OpenAPIConfiguration(
        registry=registry,
        include_validation_error=include_validation_error,
        include_http_exceptions=include_http_exceptions,
        include_internal_error=include_internal_error,
    )
    if installed is not None:
        if not isinstance(installed, _OpenAPIInstallation):
            msg = "application contains invalid fastapi-canon OpenAPI state"
            raise ErrorConfigurationError(msg)
        if registry is None or installed.configuration == configuration:
            return
        if installed.configuration.registry is not None:
            msg = "a different fastapi-canon OpenAPI compiler is already installed"
            raise ErrorConfigurationError(msg)
        if app.openapi_schema is not None:
            msg = "install ErrorRegistry before generating or caching OpenAPI"
            raise ErrorConfigurationError(msg)
        installed.configuration = configuration
        return

    previous_openapi = app.openapi
    installation = _OpenAPIInstallation(configuration)

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        document = previous_openapi()
        # FastAPI caches its document before our validation. Do not retain an
        # uncompiled schema if compilation fails.
        app.openapi_schema = None
        current = installation.configuration
        compiled = _compile_document(
            current.registry,
            document,
            include_validation_error=current.include_validation_error,
            include_http_exceptions=current.include_http_exceptions,
            include_internal_error=current.include_internal_error,
            inherited=_inherited_operations(app),
        )
        app.openapi_schema = compiled
        return compiled

    cast(Any, app).openapi = openapi
    setattr(app.state, INSTALLED_OPENAPI_STATE_KEY, installation)


@dataclass(frozen=True, slots=True)
class _OpenAPIConfiguration:
    registry: ErrorCatalog | None
    include_validation_error: bool
    include_http_exceptions: bool
    include_internal_error: bool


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
            msg = f"error {error.code!r} does not belong to this registry"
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
        status: _response_for_contracts(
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


def compile_problem_schema(
    registry: ErrorCatalog,
    error: AnyError,
    *,
    include_status: bool,
) -> dict[str, Any]:
    """Compile one standalone problem schema for any documented binding."""
    type_uri = registry.type_uri_for(error)
    if type_uri is None:
        msg = f"error {error.code!r} has no resolved problem type URI"
        raise ErrorConfigurationError(msg)
    schema = _base_problem_schema()
    schema["title"] = error.effective_schema_name
    properties = cast(dict[str, Any], schema["properties"])
    properties.update(
        {
            "type": {"type": "string", "format": "uri-reference", "const": type_uri},
            "title": {"type": "string"},
            "status": {"type": "integer", "const": error.status},
            "code": {"type": "string", "const": error.code},
        }
    )

    required = cast(list[str], schema["required"])
    if not include_status:
        properties.pop("status")
        required.remove("status")
    if error.extensions_model is not None:
        extension_schema = error.extensions_model.model_json_schema(
            mode="serialization", by_alias=True
        )
        extension_properties = extension_schema.get("properties", {})
        properties.update(extension_properties)
        required.extend(extension_schema.get("required", []))
        if "$defs" in extension_schema:
            schema["$defs"] = copy.deepcopy(extension_schema["$defs"])
    elif isinstance(error.extensions, Mapping):
        for name, value in error.extensions.items():
            properties[name] = _schema_for_static_value(value)
            required.append(name)

    if error.example is not None:
        example = _thaw(error.example)
        _validate_example(error, type_uri, example)
        if not include_status:
            example.pop("status", None)
        schema["examples"] = [example]
    return schema


class _OpenAPIInstallation:
    def __init__(
        self,
        configuration: _OpenAPIConfiguration,
    ) -> None:
        self.configuration = configuration


def _inherited_operations(
    app: FastAPI,
) -> dict[str, tuple[tuple[AnyError, ...], tuple[int, ...]]]:
    # The routing facade loads route classes that use this module's contract marker.
    from fastapi_canon.routing.traversal import iter_contract_routes

    result: dict[str, tuple[tuple[AnyError, ...], tuple[int, ...]]] = {}
    for path, route in iter_contract_routes(app.routes, include_mounts=False):
        errors, statuses = inherited_contract(route)
        if errors or statuses:
            for method in getattr(route, "methods", None) or ():
                result[f"{method} {path}"] = (errors, statuses)
    return result


def _compile_document(
    registry: ErrorCatalog | None,
    document: dict[str, Any],
    *,
    include_validation_error: bool,
    include_http_exceptions: bool,
    include_internal_error: bool = False,
    inherited: Mapping[str, tuple[tuple[AnyError, ...], tuple[int, ...]]] | None = None,
) -> dict[str, Any]:
    result = copy.deepcopy(document)
    components = result.setdefault("components", {}).setdefault("schemas", {})
    if registry is not None:
        _add_problem_component(components, "Problem", _base_problem_schema())

        for error in registry.errors:
            _add_problem_component(
                components,
                error.effective_schema_name,
                _compile_error_schema(registry, error),
            )

    if include_validation_error:
        if registry is None:
            msg = "validation error normalization requires an error registry"
            raise ErrorConfigurationError(msg)
        _add_problem_component(
            components,
            "RequestValidationProblem",
            _request_validation_schema(registry),
        )

    if include_internal_error:
        if registry is None or registry.type_base is None:
            raise ErrorConfigurationError(
                "internal error normalization requires type_base"
            )
        _add_problem_component(
            components, "InternalServerProblem", _internal_error_schema(registry)
        )

    operation_ids: dict[str, str] = {}
    for path, operation in iter_operations(result):
        operation_id = operation.get("operationId")
        if operation_id is not None:
            if not isinstance(operation_id, str) or not operation_id.strip():
                raise ErrorConfigurationError(
                    f"route {path!r} has an invalid operationId"
                )
            previous = operation_ids.get(operation_id)
            if previous is not None:
                raise ErrorConfigurationError(
                    f"duplicate operationId {operation_id!r} on {previous} and {path}; "
                    "declare a unique operation_id for each operation"
                )
            operation_ids[operation_id] = path

        stream = operation.get("x-canon-stream")
        if stream is not None:
            if stream.get("version") != 1:
                raise ErrorConfigurationError(
                    "Canon streams require an installed error registry"
                )
            identities = stream.pop("errorIds", [])
            if inherited is not None and path in inherited:
                shared, _ = inherited[path]
                identities = list(
                    dict.fromkeys((*identities, *(str(id(error)) for error in shared)))
                )
            lookup = (
                {str(id(error)): error for error in registry.errors}
                if registry is not None
                else {}
            )
            if any(identity not in lookup for identity in identities):
                raise ErrorConfigurationError("Canon stream declares an unknown error")
            stream["problemEvent"] = "canon.problem"
            stream["completeEvent"] = "canon.complete"
            stream["problems"] = []
            for identity in identities:
                assert registry is not None
                error = lookup[identity]
                name = error.effective_schema_name + "Embedded"
                schema = compile_problem_schema(registry, error, include_status=False)
                _add_problem_component(
                    components, name, _rewrite_local_definitions(schema, name)
                )
                stream["problems"].append({"$ref": f"#/components/schemas/{name}"})
        responses = operation.setdefault("responses", {})
        if stream is not None:
            _compile_stream_contract(stream, responses, components, registry=registry)

        _errors, http_statuses, _success = contracts_from_responses(
            path, responses, registry
        )
        if inherited is not None and path in inherited:
            if registry is None:
                raise ErrorConfigurationError(
                    "inherited router errors require an error registry"
                )
            if operation.get("callbacks") == {}:
                # Only Canon's contract markers were callbacks of this operation.
                del operation["callbacks"]
            shared, shared_statuses = inherited[path]
            _compose_inherited_responses(
                path,
                responses,
                registry,
                shared=(shared, shared_statuses),
                local=(_errors, http_statuses),
            )
            _errors, http_statuses, _success = contracts_from_responses(
                path, responses, registry
            )
        if http_statuses and not include_http_exceptions:
            msg = (
                f"route {path!r} declares normalized HTTP responses, "
                "but HTTP exception normalization is disabled"
            )
            raise ErrorConfigurationError(msg)
        for status in http_statuses:
            _add_problem_component(
                components, _http_component_name(status), _http_problem_schema(status)
            )
        for response in responses.values():
            if isinstance(response, dict):
                if ERRORS_EXTENSION in response or HTTP_STATUSES_EXTENSION in response:
                    _identify_problem_types(path, response, components)
                response.pop(ERRORS_EXTENSION, None)
                response.pop(HTTP_STATUSES_EXTENSION, None)
                success_media_type = response.pop(SUCCESS_EXTENSION, _MISSING)
                if success_media_type is not _MISSING:
                    _retain_success_content(response, success_media_type)
        if include_validation_error:
            _replace_default_validation_response(responses)
            if "422" in responses:
                _add_builtin_response(
                    components,
                    responses,
                    422,
                    code="request_validation_error",
                    component="RequestValidationProblem",
                    title="Request validation failed",
                )
        if include_internal_error:
            _add_builtin_response(
                components,
                responses,
                500,
                code="internal_server_error",
                component="InternalServerProblem",
                title="Internal Server Error",
            )

    return result


def _compile_error_schema(
    registry: ErrorCatalog,
    error: AnyError,
) -> dict[str, Any]:
    """Adapt the shared problem schema to OpenAPI component references."""
    return cast(
        dict[str, Any],
        _rewrite_local_definitions(
            compile_problem_schema(registry, error, include_status=True),
            error.effective_schema_name,
        ),
    )


def _compose_inherited_responses(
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
        if existing is not None and not (
            ERRORS_EXTENSION in existing
            or HTTP_STATUSES_EXTENSION in existing
            or (status == 422 and _is_default_validation_response(existing))
        ):
            msg = (
                f"route {path!r} inherits response status {status} from an "
                "including router, which conflicts with a FastAPI responses "
                "declaration"
            )
            raise ErrorConfigurationError(msg)
        responses[key] = generated[status]


def _retain_success_content(response: dict[str, Any], media_type: object) -> None:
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


def _response_for_contracts(
    errors: Sequence[AnyError], *, http_status: int | None
) -> OpenAPIResponse:
    references = [
        f"#/components/schemas/{error.effective_schema_name}" for error in errors
    ]
    titles = [error.title for error in errors]
    codes = [error.code for error in errors]
    if http_status is not None:
        references.append(f"#/components/schemas/{_http_component_name(http_status)}")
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
                "mapping": {
                    code: reference
                    for code, reference in zip(codes, references, strict=True)
                },
            },
        }
        description = "Possible problems: " + ", ".join(titles)

    response: OpenAPIResponse = {
        "description": description,
        "content": {_PROBLEM_MEDIA_TYPE: {"schema": schema}},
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
            candidate = _thaw(definition)
            if existing is not None and headers[existing] != candidate:
                msg = f"conflicting OpenAPI header {name!r} for status {error.status}"
                raise ErrorConfigurationError(msg)
            headers[name] = candidate
    if headers:
        response["headers"] = headers
    return response


def _identify_problem_types(
    path: str, response: dict[str, Any], components: dict[str, Any]
) -> None:
    """Resolve identities after composition has supplied all problem type URIs."""
    schema = response["content"][_PROBLEM_MEDIA_TYPE]["schema"]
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


def _http_problem_schema(status: int) -> dict[str, Any]:
    schema = _base_problem_schema()
    schema["title"] = _http_component_name(status)
    properties = cast(dict[str, Any], schema["properties"])
    properties.update(
        {
            "type": {
                "type": "string",
                "format": "uri-reference",
                "const": "about:blank",
            },
            "title": {"type": "string"},
            "status": {"type": "integer", "const": status},
            "code": {"type": "string", "const": f"http_{status}"},
        }
    )
    return schema


def _http_component_name(status: int) -> str:
    return f"Http{status}Problem"


def _merge_error_responses(
    target: dict[str, Any], generated: Mapping[int | str, dict[str, Any]]
) -> None:
    for status, response in generated.items():
        key = str(status)
        existing = target.get(key)
        if existing is None:
            target[key] = response
            continue
        content = existing.setdefault("content", {})
        if _PROBLEM_MEDIA_TYPE in content:
            msg = f"manual response {key} already defines {_PROBLEM_MEDIA_TYPE!r}"
            raise ErrorConfigurationError(msg)
        content[_PROBLEM_MEDIA_TYPE] = response["content"][_PROBLEM_MEDIA_TYPE]
        _merge_response_members(existing, response, key)


def _merge_response_members(
    existing: dict[str, Any], generated: dict[str, Any], status: str
) -> None:
    generated_headers = cast(dict[str, Any], generated.get("headers", {}))
    existing_headers = existing.setdefault("headers", {}) if generated_headers else {}
    for name, definition in generated_headers.items():
        collision = next(
            (known for known in existing_headers if known.lower() == name.lower()), None
        )
        if collision is not None and existing_headers[collision] != definition:
            msg = f"manual response {status} conflicts on header {name!r}"
            raise ErrorConfigurationError(msg)
        existing_headers[name] = definition


def _replace_default_validation_response(responses: dict[str, Any]) -> None:
    response = responses.get("422")
    if not isinstance(response, dict) or not _is_default_validation_response(response):
        return
    content = response["content"]
    content.pop("application/json")
    content[_PROBLEM_MEDIA_TYPE] = {
        "schema": {"$ref": "#/components/schemas/RequestValidationProblem"}
    }
    response["description"] = "Request validation failed"


def _is_default_validation_response(response: Any) -> bool:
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


def _request_validation_schema(registry: ErrorCatalog) -> dict[str, Any]:
    if registry.type_base is None:
        msg = "type_base is required for the request validation schema"
        raise ErrorConfigurationError(msg)
    schema = _base_problem_schema()
    properties = cast(dict[str, Any], schema["properties"])
    properties.update(
        {
            "type": {
                "type": "string",
                "format": "uri-reference",
                "const": f"{registry.type_base}/request_validation_error",
            },
            "title": {"type": "string"},
            "status": {"type": "integer", "const": 422},
            "code": {"type": "string", "const": "request_validation_error"},
            "errors": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "code": {"type": "string"},
                        "detail": {"type": "string"},
                        "pointer": {"type": "string"},
                        "parameter": {"type": "string"},
                        "in": {
                            "type": "string",
                            "enum": ["path", "query", "header", "cookie"],
                        },
                    },
                    "required": ["code", "detail"],
                    "additionalProperties": False,
                },
            },
        }
    )
    cast(list[str], schema["required"]).append("errors")
    schema["title"] = "RequestValidationProblem"
    return schema


def _rewrite_local_definitions(value: Any, component: str) -> Any:
    if isinstance(value, dict):
        return {
            key: (
                item.replace("#/$defs/", f"#/components/schemas/{component}/$defs/")
                if key == "$ref" and isinstance(item, str)
                else _rewrite_local_definitions(item, component)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_rewrite_local_definitions(item, component) for item in value]
    return value


def _schema_for_static_value(value: JsonValue) -> dict[str, Any]:
    thawed = _thaw(value)
    return {"const": thawed, "type": _json_type(thawed)}


def _json_type(value: object) -> str:
    match value:
        case None:
            return "null"
        case bool():
            return "boolean"
        case int():
            return "integer"
        case float():
            return "number"
        case str():
            return "string"
        case list():
            return "array"
        case _:
            return "object"


def _validate_example(error: AnyError, type_uri: str, example: dict[str, Any]) -> None:
    expected = {
        "type": type_uri,
        "status": error.status,
        "code": error.code,
    }
    for name, value in expected.items():
        if example.get(name) != value:
            msg = f"example for error {error.code!r} has invalid {name!r}"
            raise ErrorConfigurationError(msg)
    if isinstance(error.extensions, Mapping):
        for name, value in error.extensions.items():
            if example.get(name) != _thaw(value):
                msg = (
                    f"example for error {error.code!r} has invalid extension "
                    f"member {name!r}"
                )
                raise ErrorConfigurationError(msg)
    try:
        Problem.model_validate(example)
        if error.extensions_model is not None:
            extension_values = {
                name: value
                for name, value in example.items()
                if name not in {"type", "title", "status", "code", "detail", "instance"}
            }
            error.extensions_model.model_validate(extension_values)
    except ValidationError as validation_error:
        msg = f"example for error {error.code!r} has invalid extension members"
        raise ErrorConfigurationError(msg) from validation_error


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


def _compile_stream_contract(
    profile: dict[str, Any],
    responses: dict[str, Any],
    components: dict[str, Any],
    *,
    registry: ErrorCatalog | None,
) -> None:
    base = registry.type_base if registry is not None else None
    internal_type = (
        f"{base}/internal_server_error"
        if base
        else "urn:fastapi-canon:internal_server_error"
    )
    internal = _base_problem_schema()
    internal["properties"].pop("status")
    internal["required"].remove("status")
    internal["properties"]["type"]["const"] = internal_type
    internal["properties"]["code"]["const"] = "internal_server_error"
    name = "CanonInternalServerErrorEmbedded"
    _add_problem_component(components, name, internal)
    problems = [*profile["problems"], {"$ref": f"#/components/schemas/{name}"}]
    for status, response in responses.items():
        media = response.get("content", {}).get("text/event-stream")
        if not str(status).startswith("2") or not isinstance(media, dict):
            continue
        business = copy.deepcopy(media.get("itemSchema"))
        if not isinstance(business, dict):
            raise ErrorConfigurationError(
                "Canon streams require a typed SSE item schema"
            )
        profile["businessItemSchema"] = copy.deepcopy(business)
        business.setdefault("properties", {}).setdefault("event", {}).update(
            {"not": {"pattern": "^canon\\."}}
        )

        def control(event: str, data: dict[str, Any]) -> dict[str, Any]:
            return {
                "type": "object",
                "properties": {
                    "event": {"type": "string", "const": event},
                    "data": {
                        "type": "string",
                        "contentMediaType": "application/json",
                        "contentSchema": data,
                    },
                },
                "required": ["event", "data"],
            }

        media["itemSchema"] = {
            "oneOf": [
                business,
                control("canon.problem", {"anyOf": problems}),
                control("canon.complete", {"type": "object", "maxProperties": 0}),
            ]
        }


def _add_problem_component(
    components: dict[str, Any], name: str, schema: dict[str, Any]
) -> None:
    """Register a Canon-owned problem schema with its ownership marker."""
    schema = {**schema, "x-canon-problem": True}
    existing = components.get(name)
    if existing is not None and existing != schema:
        msg = f"OpenAPI component {name!r} already exists with another schema"
        raise ErrorConfigurationError(msg)
    components[name] = schema


def _add_builtin_response(
    components: dict[str, Any],
    responses: dict[str, Any],
    status: int,
    *,
    code: str,
    component: str,
    title: str,
) -> None:
    """Include framework failures in the same union as declared domain failures."""
    reference = f"#/components/schemas/{component}"
    response = responses.setdefault(str(status), {"description": title})
    # Explicit manual response references remain application-owned.
    if "$ref" in response:
        return
    content = response.setdefault("content", {})
    problem = content.setdefault(_PROBLEM_MEDIA_TYPE, {"schema": {"$ref": reference}})
    schema = problem["schema"]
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


def _internal_error_schema(registry: ErrorCatalog) -> dict[str, Any]:
    schema = _base_problem_schema()
    schema["title"] = "InternalServerProblem"
    schema["properties"].update(
        {
            "type": {
                "type": "string",
                "format": "uri-reference",
                "const": f"{registry.type_base}/internal_server_error",
            },
            "title": {"type": "string"},
            "status": {"type": "integer", "const": 500},
            "code": {"type": "string", "const": "internal_server_error"},
        }
    )
    return schema


def _base_problem_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "title": "Problem",
        "description": "RFC 9457 Problem Details with a stable application code.",
        "properties": {
            "type": {"type": "string", "format": "uri-reference"},
            "title": {"type": "string"},
            "status": {"type": "integer", "minimum": 100, "maximum": 599},
            "code": {"type": "string", "pattern": "^[a-z][a-z0-9_]{2,}$"},
            "detail": {"type": "string"},
            "instance": {"type": "string", "format": "uri-reference"},
        },
        "required": ["type", "title", "status", "code"],
        "additionalProperties": True,
    }
