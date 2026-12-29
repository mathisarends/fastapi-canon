from __future__ import annotations

import copy
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple, cast, override

from fastapi import FastAPI
from starlette.routing import BaseRoute, Match, NoMatchFound
from starlette.types import Receive, Scope, Send

from fastapi_canon.errors import CanonStateError, ErrorConfigurationError
from fastapi_canon.traversal import iter_contract_routes

from .contracts import (
    BODY_LIMIT_EXTENSION,
    ERRORS_EXTENSION,
    HTTP_STATUSES_EXTENSION,
    SUCCESS_EXTENSION,
    AnyError,
    ErrorCatalog,
    contracts_from_responses,
    errors_by_identity,
    iter_operations,
)
from .responses import (
    add_body_limit_response,
    add_builtin_response,
    compose_inherited_responses,
    drop_unreferenced_validation_schemas,
    identify_problem_types,
    replace_default_validation_response,
    retain_success_content,
)
from .schemas import (
    add_problem_component,
    compile_error_schema,
    compile_problem_schema,
    generic_problem_schema,
    http_component_name,
    http_problem_schema,
    internal_error_schema,
    request_validation_schema,
    rewrite_local_definitions,
)
from .streams import compile_stream_contract
from .types import JsonValue

if TYPE_CHECKING:
    from starlette.datastructures import URLPath

_MISSING = object()


class InheritedContract(BaseRoute):
    def __init__(
        self,
        errors: tuple[AnyError, ...],
        http_statuses: tuple[int, ...],
        *,
        feature_errors: tuple[AnyError, ...] = (),
    ) -> None:
        self.errors = errors
        self.http_statuses = http_statuses
        self.feature_errors = feature_errors
        self.include_in_schema = False

    @override
    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        return Match.NONE, {}

    def url_path_for(self, name: str, /, **path_params: Any) -> URLPath:
        raise NoMatchFound(name, path_params)

    @override
    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        raise CanonStateError("An inherited error contract is not an endpoint")


class InheritedResponses(NamedTuple):
    router_errors: tuple[AnyError, ...]
    http_statuses: tuple[int, ...]
    feature_errors: tuple[AnyError, ...]


def inherited_contract(route: object) -> InheritedResponses:
    markers = [
        callback
        for callback in getattr(route, "callbacks", None) or ()
        if isinstance(callback, InheritedContract)
    ]
    errors: dict[int, AnyError] = {}
    feature_errors: dict[int, AnyError] = {}
    statuses: dict[int, None] = {}
    for marker in markers:
        errors.update((id(error), error) for error in marker.errors)
        feature_errors.update((id(error), error) for error in marker.feature_errors)
        statuses.update(dict.fromkeys(marker.http_statuses))
    return InheritedResponses(
        tuple(errors.values()), tuple(statuses), tuple(feature_errors.values())
    )


def install_openapi(
    registry: ErrorCatalog,
    app: FastAPI,
    *,
    include_validation_errors: bool,
    include_http_exceptions: bool,
    include_internal_error: bool = False,
) -> None:
    previous_openapi = app.openapi

    def openapi() -> dict[str, JsonValue]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        document = previous_openapi()
        app.openapi_schema = None
        body_limited = _body_limited_operations(app) if include_http_exceptions else ()
        compiled = _compile_document(
            registry,
            document,
            include_validation_errors=include_validation_errors,
            include_http_exceptions=include_http_exceptions,
            include_internal_error=include_internal_error,
            inherited=_inherited_operations(app),
            body_limited=body_limited,
        )
        app.openapi_schema = compiled
        return compiled

    cast(Any, app).openapi = openapi


def _inherited_operations(app: FastAPI) -> dict[str, InheritedResponses]:
    result: dict[str, InheritedResponses] = {}
    for path, route in iter_contract_routes(app.routes, include_mounts=False):
        contract = inherited_contract(route)
        if any(contract):
            for method in getattr(route, "methods", None) or ():
                result[f"{method} {path}"] = contract
    return result


def _body_limited_operations(app: FastAPI) -> frozenset[str]:
    result: set[str] = set()
    for path, route in iter_contract_routes(app.routes, include_mounts=False):
        limits = (app.max_body_size, getattr(route, "max_body_size", None))
        if limits != (None, None):
            methods = getattr(route, "methods", None) or ()
            result.update(f"{method} {path}" for method in methods)
    return frozenset(result)


def _compile_document(  # noqa: C901, PLR0912, PLR0915 -- adds each document part in order
    registry: ErrorCatalog,
    document: dict[str, Any],
    *,
    include_validation_errors: bool,
    include_http_exceptions: bool,
    include_internal_error: bool = False,
    inherited: Mapping[str, InheritedResponses] | None = None,
    body_limited: Collection[str] = (),
) -> dict[str, JsonValue]:
    result = copy.deepcopy(document)
    components = result.setdefault("components", {}).setdefault("schemas", {})
    add_problem_component(components, "Problem", generic_problem_schema())
    for error in registry.errors:
        add_problem_component(
            components,
            error.effective_schema_name,
            compile_error_schema(registry, error),
        )

    if include_validation_errors:
        add_problem_component(
            components,
            "RequestValidationProblem",
            request_validation_schema(registry),
        )

    if include_internal_error:
        if registry.type_base is None:
            raise ErrorConfigurationError(
                "internal error normalization requires type_base"
            )
        add_problem_component(
            components, "InternalServerProblem", internal_error_schema(registry)
        )

    operation_ids: dict[str, str] = {}
    replaced_validation = False
    lookup = errors_by_identity(registry)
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
            contract = inherited.get(path) if inherited is not None else None
            errors = _stream_errors(stream, lookup, contract)
            _describe_stream_events(stream, components, registry, errors=errors)
        responses = operation.setdefault("responses", {})
        if stream is not None:
            compile_stream_contract(stream, responses, components, registry=registry)

        _errors, http_statuses, _success = contracts_from_responses(
            path, responses, lookup
        )
        if inherited is not None and path in inherited:
            if operation.get("callbacks") == {}:
                del operation["callbacks"]
            shared, shared_statuses, feature_errors = inherited[path]
            compose_inherited_responses(
                path,
                responses,
                registry,
                shared=((*feature_errors, *shared), shared_statuses),
                local=(_errors, http_statuses),
            )
            _errors, http_statuses, _success = contracts_from_responses(
                path, responses, lookup
            )
        declares_limit = operation.pop(BODY_LIMIT_EXTENSION, False)
        if path in body_limited and (declares_limit or "requestBody" in operation):
            add_body_limit_response(
                path,
                responses,
                components,
                registry=registry,
                declared=(_errors, http_statuses),
            )
        if http_statuses and not include_http_exceptions:
            msg = (
                f"route {path!r} declares normalized HTTP responses, "
                "but HTTP exception normalization is disabled"
            )
            raise ErrorConfigurationError(msg)
        for status in http_statuses:
            add_problem_component(
                components, http_component_name(status), http_problem_schema(status)
            )
        for response in responses.values():
            if isinstance(response, dict):
                if ERRORS_EXTENSION in response or HTTP_STATUSES_EXTENSION in response:
                    identify_problem_types(path, response, components)
                response.pop(ERRORS_EXTENSION, None)
                response.pop(HTTP_STATUSES_EXTENSION, None)
                success_media_type = response.pop(SUCCESS_EXTENSION, _MISSING)
                if success_media_type is not _MISSING:
                    retain_success_content(response, success_media_type)
        if include_validation_errors:
            replaced_validation |= replace_default_validation_response(responses)
            if "422" in responses:
                add_builtin_response(
                    components,
                    responses,
                    422,
                    code="validation_error",
                    component="RequestValidationProblem",
                    title="Request validation failed",
                )
        if include_internal_error:
            add_builtin_response(
                components,
                responses,
                500,
                code="internal_error",
                component="InternalServerProblem",
                title="Internal Server Error",
            )

    if replaced_validation:
        drop_unreferenced_validation_schemas(result)
    return result


def _stream_errors(
    stream: dict[str, Any],
    lookup: Mapping[str, AnyError],
    inherited: InheritedResponses | None,
) -> list[AnyError]:
    if stream.get("version") != 1:
        raise ErrorConfigurationError(
            "Canon event streams require an installed error catalog"
        )
    identities = stream.pop("errorIds", [])
    if inherited is not None:
        shared = (str(id(error)) for error in inherited.router_errors)
        identities = list(dict.fromkeys((*identities, *shared)))
    if any(identity not in lookup for identity in identities):
        raise ErrorConfigurationError("Canon event stream declares an unknown error")
    return [lookup[identity] for identity in identities]


def _describe_stream_events(
    stream: dict[str, Any],
    components: dict[str, Any],
    registry: ErrorCatalog,
    *,
    errors: Collection[AnyError],
) -> None:
    stream["problemEvent"] = "canon.problem"
    stream["completeEvent"] = "canon.complete"
    stream["problems"] = []
    for error in errors:
        name = error.effective_schema_name + "Embedded"
        schema = compile_problem_schema(registry, error, include_status=False)
        add_problem_component(components, name, rewrite_local_definitions(schema, name))
        stream["problems"].append({"$ref": f"#/components/schemas/{name}"})
