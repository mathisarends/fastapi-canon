from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from fastapi import FastAPI
from starlette.routing import BaseRoute, Match, NoMatchFound
from starlette.types import Receive, Scope, Send

from fastapi_canon.errors import CanonStateError, ErrorConfigurationError

from .contracts import (
    ERRORS_EXTENSION,
    HTTP_STATUSES_EXTENSION,
    INSTALLED_OPENAPI_STATE_KEY,
    SUCCESS_EXTENSION,
    AnyError,
    ErrorCatalog,
    contracts_from_responses,
    errors_by_identity,
    iter_operations,
)
from .responses import (
    add_builtin_response,
    compose_inherited_responses,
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
        raise CanonStateError("An inherited error contract is not an endpoint")


def inherited_contract(route: object) -> tuple[tuple[AnyError, ...], tuple[int, ...]]:
    markers = [
        callback
        for callback in getattr(route, "callbacks", None) or ()
        if isinstance(callback, InheritedContract)
    ]
    errors: dict[int, AnyError] = {}
    statuses: dict[int, None] = {}
    for marker in markers:
        errors.update((id(error), error) for error in marker.errors)
        statuses.update(dict.fromkeys(marker.http_statuses))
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

    def openapi() -> dict[str, JsonValue]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        document = previous_openapi()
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


class _OpenAPIInstallation:
    def __init__(
        self,
        configuration: _OpenAPIConfiguration,
    ) -> None:
        self.configuration = configuration


def _inherited_operations(
    app: FastAPI,
) -> dict[str, tuple[tuple[AnyError, ...], tuple[int, ...]]]:
    from fastapi_canon.traversal import iter_contract_routes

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
) -> dict[str, JsonValue]:
    result = copy.deepcopy(document)
    components = result.setdefault("components", {}).setdefault("schemas", {})
    if registry is not None:
        add_problem_component(components, "Problem", generic_problem_schema())

        for error in registry.errors:
            add_problem_component(
                components,
                error.effective_schema_name,
                compile_error_schema(registry, error),
            )

    if include_validation_error:
        if registry is None:
            msg = "validation error normalization requires an error registry"
            raise ErrorConfigurationError(msg)
        add_problem_component(
            components,
            "RequestValidationProblem",
            request_validation_schema(registry),
        )

    if include_internal_error:
        if registry is None or registry.type_base is None:
            raise ErrorConfigurationError(
                "internal error normalization requires type_base"
            )
        add_problem_component(
            components, "InternalServerProblem", internal_error_schema(registry)
        )

    operation_ids: dict[str, str] = {}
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
                add_problem_component(
                    components, name, rewrite_local_definitions(schema, name)
                )
                stream["problems"].append({"$ref": f"#/components/schemas/{name}"})
        responses = operation.setdefault("responses", {})
        if stream is not None:
            compile_stream_contract(stream, responses, components, registry=registry)

        _errors, http_statuses, _success = contracts_from_responses(
            path, responses, lookup
        )
        if inherited is not None and path in inherited:
            if registry is None:
                raise ErrorConfigurationError(
                    "inherited router errors require an error registry"
                )
            if operation.get("callbacks") == {}:
                del operation["callbacks"]
            shared, shared_statuses = inherited[path]
            compose_inherited_responses(
                path,
                responses,
                registry,
                shared=(shared, shared_statuses),
                local=(_errors, http_statuses),
            )
            _errors, http_statuses, _success = contracts_from_responses(
                path, responses, lookup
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
        if include_validation_error:
            replace_default_validation_response(responses)
            if "422" in responses:
                add_builtin_response(
                    components,
                    responses,
                    422,
                    code="request_validation_error",
                    component="RequestValidationProblem",
                    title="Request validation failed",
                )
        if include_internal_error:
            add_builtin_response(
                components,
                responses,
                500,
                code="internal_server_error",
                component="InternalServerProblem",
                title="Internal Server Error",
            )

    return result
