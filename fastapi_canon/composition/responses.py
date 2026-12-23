from inspect import signature
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.datastructures import DefaultPlaceholder
from fastapi.routing import APIRoute
from fastapi.utils import is_body_allowed_for_status_code
from starlette.types import ExceptionHandler

from fastapi_canon.diagnostics import CheckIssue
from fastapi_canon.error import ErrorRegistry, installed_catalog
from fastapi_canon.error.contracts import DEFAULT_TYPE_BASE, SUCCESS_EXTENSION
from fastapi_canon.errors import ErrorConfigurationError, FeatureConfigurationError
from fastapi_canon.routing import (
    HttpRouter,
    route_provenance,
)
from fastapi_canon.traversal import iter_contract_routes

from .configuration import CompositionConfig
from .errors import merge_errors

_BROAD_EXCEPTIONS = frozenset(
    {
        Exception,
        ValueError,
        TypeError,
        KeyError,
        LookupError,
        RuntimeError,
        AttributeError,
        OSError,
    }
)


def prepare_registry(
    app: FastAPI | None,
    composition: CompositionConfig,
    routers: tuple[APIRouter, ...] | None,
) -> ErrorRegistry:
    registries = tuple(
        (feature.name, feature_registry)
        for feature in composition.all_features
        if (feature_registry := feature.error_registry) is not None
    )
    if composition.router_factory is not None and routers:
        root = routers[0]
        if isinstance(root, HttpRouter) and root.error_registry is not None:
            registries = (("router_factory", root.error_registry), *registries)
    registry = merge_errors(
        registries,
        name=composition.errors.registry_name,
        type_base=composition.errors.type_base,
    )
    installed_registry = installed_catalog(app)
    if registry is None and isinstance(installed_registry, ErrorRegistry):
        return installed_registry
    return ErrorRegistry.merge(
        *((registry,) if registry is not None else ()),
        name=composition.errors.registry_name,
        type_base=(
            composition.errors.type_base
            or (registry.type_base if registry is not None else None)
            or DEFAULT_TYPE_BASE
        ),
    )


def broad_error_issues(
    registry: ErrorRegistry, composition: CompositionConfig
) -> tuple[CheckIssue, ...]:
    issues: list[CheckIssue] = []
    for error in registry.errors:
        if error.exception not in _BROAD_EXCEPTIONS:
            continue
        name = error.exception.__name__
        exposure = (
            " Its detail callable exposes their messages."
            if callable(error.detail)
            else ""
        )
        issues.append(
            CheckIssue(
                "canon.errors.W001",
                f"Error {error.code!r} maps {name}, which internal bugs also raise."
                + exposure,
                f"Map an exception class your application owns instead of {name}.",
                severity="warning",
                feature_names=tuple(
                    feature.name
                    for feature in composition.all_features
                    if (owned := feature.error_registry) is not None
                    and error in owned.errors
                ),
            )
        )
    return tuple(issues)


def flatten_handlers(
    composition: CompositionConfig,
) -> tuple[tuple[type[Exception], ExceptionHandler], ...]:
    handlers: list[tuple[type[Exception], ExceptionHandler]] = []
    for feature in composition.all_features:
        handlers.extend(feature.exception_handlers.items())
    return tuple(handlers)


def validate_handlers(app: FastAPI, composition: CompositionConfig) -> None:
    seen: dict[type[Exception], str] = {}
    for feature in composition.all_features:
        for exception in feature.exception_handlers:
            previous = seen.get(exception)
            if previous is not None:
                msg = (
                    f"features {previous!r} and {feature.name!r} define an "
                    "exception handler for "
                    f"{exception.__qualname__}"
                )
                raise FeatureConfigurationError(msg)
            seen[exception] = feature.name
            if exception in app.exception_handlers:
                msg = (
                    f"feature {feature.name!r} defines an exception handler for "
                    f"{exception.__qualname__}, but the application already "
                    "defines one"
                )
                raise FeatureConfigurationError(msg)


def validate_error_installation(
    app: FastAPI,
    validation_app: FastAPI,
    handlers: tuple[tuple[type[Exception], ExceptionHandler], ...],
    *,
    registry: ErrorRegistry,
    include_validation_error: bool,
    include_http_exceptions: bool,
    include_unhandled_error: bool,
) -> tuple[CheckIssue, ...]:
    if app.openapi_schema is not None:
        msg = "install features before generating or caching OpenAPI"
        raise FeatureConfigurationError(msg)
    validation_app.router.routes[:0] = app.router.routes
    installed_registry = installed_catalog(app)
    if installed_registry is registry:
        try:
            registry.install(
                app,
                include_validation_error=include_validation_error,
                include_http_exceptions=include_http_exceptions,
                include_unhandled_error=include_unhandled_error,
            )
            registry.install(
                validation_app,
                include_validation_error=include_validation_error,
                include_http_exceptions=include_http_exceptions,
                include_unhandled_error=include_unhandled_error,
            )
        except ErrorConfigurationError as error:
            raise FeatureConfigurationError(str(error)) from error
    validation_app.exception_handlers.update(app.exception_handlers)
    for exception, handler in handlers:
        validation_app.add_exception_handler(exception, handler)
    try:
        registry.install(
            validation_app,
            include_validation_error=include_validation_error,
            include_http_exceptions=include_http_exceptions,
            include_unhandled_error=include_unhandled_error,
        )
        document = validation_app.openapi()
    except ErrorConfigurationError as error:
        raise FeatureConfigurationError(str(error)) from error
    return raw_get_response_issues(validation_app, document)


def raw_get_response_issues(
    app: FastAPI, document: dict[str, Any]
) -> tuple[CheckIssue, ...]:
    issues: list[CheckIssue] = []
    paths = document.get("paths", {})
    for path, route in iter_contract_routes(app.router.routes, include_mounts=False):
        if not isinstance(getattr(route, "original_route", route), APIRoute):
            continue
        if not route.include_in_schema or "GET" not in route.methods:
            continue
        status = _raw_success_status(route)
        if status is None:
            continue
        operation = paths.get(path, {}).get("get", {})
        response = operation.get("responses", {}).get(str(status))
        if not isinstance(response, dict) or "$ref" in response:
            continue
        if isinstance(response.get("content"), dict):
            continue
        provenance = route_provenance(route.openapi_extra)
        if provenance is not None and provenance.empty_response_status == status:
            continue
        declared = route.responses.get(status, route.responses.get(str(status), {}))
        if declared.get(SUCCESS_EXTENSION) == "":
            continue
        operation_id = operation.get("operationId", route.unique_id)
        issues.append(
            CheckIssue(
                "canon.contracts.W001",
                f"GET {path} ({operation_id}) has no documented content for its raw {status} response",
                f'Declare response=CanonResponse.binary("*/*", status={status}) with the actual media type or range, '
                f"or use CanonResponse.empty(status={status}) for an intentionally bodyless response.",
                severity="warning",
                locations=(f"GET {path}",),
            )
        )
    return tuple(issues)


def _raw_success_status(route: Any) -> int | None:
    response_class = route.response_class
    if isinstance(response_class, DefaultPlaceholder):
        response_class = response_class.value
    if response_class.media_type is not None:
        return None
    status = route.status_code
    if status is None:
        parameter = signature(response_class.__init__).parameters.get("status_code")
        status = parameter.default if parameter is not None else None
    if (
        not isinstance(status, int)
        or not 200 <= status < 300
        or not is_body_allowed_for_status_code(status)
    ):
        return None
    return status
