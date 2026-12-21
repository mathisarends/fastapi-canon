from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from copy import copy
from dataclasses import dataclass, replace
from functools import cached_property, partial
from inspect import iscoroutine, signature
from typing import TYPE_CHECKING, Any, NamedTuple

from dishka import (
    DEFAULT_COMPONENT,
    AsyncContainer,
    DependencyKey,
    Provider,
    Scope,
    make_async_container,
)
from dishka.exception_base import DishkaError
from dishka.integrations.base import is_dishka_injected
from dishka.integrations.fastapi import DishkaRoute
from fastapi import APIRouter, FastAPI
from fastapi.datastructures import DefaultPlaceholder
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from fastapi.utils import is_body_allowed_for_status_code
from starlette.datastructures import State
from starlette.routing import Route, WebSocketRoute, compile_path
from starlette.types import ExceptionHandler

from fastapi_canon.composition.configuration import CompositionConfig, background_plan
from fastapi_canon.composition.errors import merge_errors
from fastapi_canon.composition.introspection import (
    FeatureSource,
    describe_composition,
    http_routes,
    operation_headers,
)
from fastapi_canon.composition.lifespans import lifespan_injection
from fastapi_canon.composition.middleware import middleware_dependencies
from fastapi_canon.composition.scopes import (
    dependency_available,
    identity_provider,
    scoped_factories,
    scoped_providers,
)
from fastapi_canon.diagnostics import (
    CheckContext,
    CheckIssue,
    CheckReport,
    CheckResult,
    CompositionInfo,
    OperationInfo,
    qualified_name,
)
from fastapi_canon.error import ErrorCatalog, ErrorRegistry, installed_catalog
from fastapi_canon.error.contracts import DEFAULT_TYPE_BASE, SUCCESS_EXTENSION
from fastapi_canon.errors import ErrorConfigurationError, FeatureConfigurationError
from fastapi_canon.integration import (
    Installer,
    Integration,
    IntegrationContext,
    IntegrationError,
    IntegrationRoute,
    ProviderContext,
    RouteContext,
    attached_route,
)
from fastapi_canon.openapi import install_openapi_contracts
from fastapi_canon.routing.gates import AuthenticationDependency
from fastapi_canon.routing.http import CanonRouter, RouteDependency, route_provenance
from fastapi_canon.routing.injected_route import InjectedRoute, endpoint_dependencies
from fastapi_canon.routing.injection import injected_resolver_dependency
from fastapi_canon.routing.traversal import iter_contract_routes

if TYPE_CHECKING:
    from fastapi_canon.composition.feature import Feature
    from fastapi_canon.error.types import JsonValue


@dataclass(frozen=True, slots=True)
class ValidatedSchema:
    document: Mapping[str, JsonValue]
    operations: tuple[OperationInfo, ...]

    def matches(self, app: FastAPI) -> bool:
        return self.operations == operation_headers(app.router)


@dataclass(frozen=True, slots=True)
class Preparation:
    report: CheckReport
    routers: tuple[APIRouter, ...]
    registry: ErrorRegistry | None
    container: AsyncContainer | None
    description: CompositionInfo | None
    missing_dependency: ModuleNotFoundError | None
    installers: tuple[Installer, ...]
    schema: ValidatedSchema | None


@dataclass(frozen=True, slots=True)
class MaterializedProvider:
    feature_name: str
    provider: Provider


class WebSocketPathError(FeatureConfigurationError):
    def __init__(self, issue: CheckIssue) -> None:
        super().__init__(issue.message)
        self.issue = issue


def prepare_composition(app: FastAPI, composition: CompositionConfig) -> Preparation:
    return _CheckComposition(app, composition)()


def prepare_standalone_container(composition: CompositionConfig) -> AsyncContainer:
    check = _CheckComposition(None, composition)
    prepared = check.provider_graph()
    if prepared.missing_dependency is not None:
        raise prepared.missing_dependency
    raise_check_errors(prepared.report)
    return prepared.container or make_async_container()


def validate_runtime_options(
    app: FastAPI | None, composition: CompositionConfig
) -> None:
    if app is not None and app.middleware_stack is not None:
        raise FeatureConfigurationError("install features before the app starts")
    if app is not None and app.openapi_schema is not None:
        raise FeatureConfigurationError(
            "install features before generating or caching OpenAPI"
        )
    enabled = {type(integration) for integration in composition.integrations.enabled}
    for feature in composition.all_features:
        for part in feature.integrations.parts:
            if part.integration not in enabled:
                name = part.integration.__name__
                raise IntegrationError(
                    "canon.integrations.E001",
                    f"Feature {feature.name!r} gives {type(part).__name__} to the "
                    f"{name} integration, but the composition does not enable it",
                    f"Configure {name} in Composition(integrations=AppIntegrations(...)).",
                )


def prepare_feature_routers(
    app: FastAPI, composition: CompositionConfig
) -> tuple[APIRouter, ...]:
    reject_duplicate_contributions(composition.all_features, "routers", "router")
    return prepare_routers(
        flatten_routers(composition.all_features),
        composition.router_factory,
        lambda prefix: validate_websocket_paths(app, composition.all_features, prefix),
    )


def validate_websocket_paths(
    app: FastAPI, features: tuple[Feature, ...], prefix: str
) -> None:
    sources = [("<application>", "", app.router)]
    sources.extend(
        (feature.name, app.router.prefix + prefix, router)
        for feature in features
        for router in feature.all_routers
    )
    seen: dict[str, _WebSocketClaim] = {}
    for owner, shared_prefix, router in sources:
        for path, route in iter_contract_routes(router.routes, include_mounts=False):
            if not isinstance(getattr(route, "original_route", route), WebSocketRoute):
                continue
            path = shared_prefix + path
            pattern = compile_path(shared_prefix + route.path)[0].pattern
            key = re.sub(r"\(\?P<[^>]+>", "(?:", pattern)
            name = route.name
            location = f"WEBSOCKET {path} ({name})"
            previous = seen.get(key)
            if previous is not None:
                raise WebSocketPathError(
                    CheckIssue(
                        "canon.routing.E004",
                        f"Duplicate WebSocket path {path!r}: {previous.owner!r} "
                        f"({previous.name}) and {owner!r} ({name})",
                        "Use distinct effective WebSocket paths or remove the duplicate contribution.",
                        feature_names=tuple(dict.fromkeys((previous.owner, owner))),
                        locations=(previous.location, location),
                    )
                )
            seen[key] = _WebSocketClaim(owner, location, name)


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
        if isinstance(root, CanonRouter) and root.error_registry is not None:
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


def prepare_container(
    composition: CompositionConfig,
    errors: ErrorCatalog | None,
    identities: frozenset[type] = frozenset(),
) -> AsyncContainer | None:
    reject_duplicate_contributions(
        composition.all_features, "providers", "provider source"
    )
    materialized = materialize_providers(
        flatten_provider_sources(composition.all_features)
    )
    reject_duplicate_materialized_providers(materialized)
    providers = tuple(item.provider for item in materialized)
    owners = {
        key: f"feature {item.feature_name!r}"
        for item in materialized
        for key in provided_keys(item.provider)
    }
    for integration in composition.integrations.enabled:
        contributed = tuple(
            integration.providers(
                ProviderContext(
                    integration_parts(composition, integration),
                    providers,
                    errors,
                    service=composition.service,
                )
            )
        )
        reject_shadowed_bindings(integration, contributed, owners)
        providers = (*providers, *contributed)
    if composition.overrides:
        materialized_overrides = materialize_providers(
            tuple(("overrides", source) for source in composition.overrides)
        )
        reject_duplicate_materialized_providers(
            (*materialized, *materialized_overrides)
        )
        overrides = tuple(item.provider for item in materialized_overrides)
        reject_unmatched_overrides(providers, overrides)
        owners.update(
            (key, "composition override")
            for provider in overrides
            for key in provided_keys(provider)
        )
        providers = (*providers, *overrides)
    for integration in composition.integrations.enabled:
        contributed = tuple(
            integration.final_providers(
                ProviderContext(
                    integration_parts(composition, integration),
                    providers,
                    errors,
                    service=composition.service,
                )
            )
        )
        reject_shadowed_bindings(integration, contributed, owners)
        providers = (*providers, *contributed)
    providers = (*providers, *scoped_providers(providers, owners.keys()))
    if identities:
        for identity in identities:
            key = DependencyKey(identity, DEFAULT_COMPONENT)
            if key in owners:
                raise FeatureConfigurationError(
                    f"{owners[key]} also binds authenticated identity {qualified_name(identity)}. "
                    "Remove the provider for the identity returned by @authenticated."
                )
        providers = (*providers, identity_provider(identities))
    return make_container(providers)


def integration_parts(
    composition: CompositionConfig, integration: Integration
) -> tuple[tuple[str, object], ...]:
    return tuple(
        (feature.name, part)
        for feature in composition.all_features
        for part in feature.integrations.parts
        if part.integration is type(integration)
    )


def nested_injections(dependant: Dependant | None) -> tuple[DependencyKey, ...]:
    pending = list(dependant.dependencies) if dependant is not None else []
    keys: list[DependencyKey] = []
    while pending:
        current = pending.pop(0)
        service = injected_resolver_dependency(current.call)
        if service is not None:
            keys.append(DependencyKey(service, DEFAULT_COMPONENT))
        pending.extend(current.dependencies)
    return tuple(dict.fromkeys(keys))


def check_installed(
    app: FastAPI, description: CompositionInfo | None, features: tuple[Feature, ...]
) -> CheckReport:
    if description is None:
        raise FeatureConfigurationError("Composition description is unavailable")
    issues: list[CheckIssue] = []
    checks: list[CheckResult] = []
    check_operations(
        operation_headers(app.router, description.operations), issues, checks
    )
    check_http_paths(
        app.router, None, (), known=description.operations, issues=issues, checks=checks
    )
    if any(
        check.name in {"http.operation_ids", "http.paths"} and check.status == "failed"
        for check in checks
    ):
        checks.append(CheckResult("http.contracts", "skipped"))
    else:
        cached = app.openapi_schema
        try:
            document = app.openapi()
        except ErrorConfigurationError as error:
            issues.append(
                CheckIssue(
                    "canon.contracts.E001",
                    str(error),
                    "Match route response contracts to the composed error catalog.",
                )
            )
            checks.append(CheckResult("http.contracts", "failed"))
        else:
            issues.extend(_raw_get_response_issues(app, document))
            checks.append(CheckResult("http.contracts", "passed"))
        finally:
            app.openapi_schema = cached
    run_feature_checks(features, description, issues, checks=checks)
    return CheckReport(tuple(issues), tuple(checks))


def check_operations(
    operations: tuple[OperationInfo, ...],
    issues: list[CheckIssue],
    checks: list[CheckResult],
) -> None:
    seen: dict[str, tuple[OperationInfo, str]] = {}
    failed = False
    for operation, method in (
        (candidate, verb) for candidate in operations for verb in candidate.methods
    ):
        if not operation.include_in_schema or operation.operation_id is None:
            continue
        previous = seen.get(operation.operation_id)
        if previous is not None:
            failed = True
            issues.append(
                CheckIssue(
                    "canon.routing.E002",
                    f"Duplicate operation ID {operation.operation_id!r}",
                    "Set distinct operation_id values on these operations.",
                    feature_names=tuple(
                        dict.fromkeys(
                            (previous[0].feature_name, operation.feature_name)
                        )
                    ),
                    locations=(
                        f"{previous[1]} {previous[0].path}",
                        f"{method} {operation.path}",
                    ),
                )
            )
        seen[operation.operation_id] = (operation, method)
    checks.append(CheckResult("http.operation_ids", "failed" if failed else "passed"))


def check_http_paths(
    application: APIRouter,
    prepared_router: APIRouter | None,
    features: tuple[Feature, ...],
    *,
    known: tuple[OperationInfo, ...],
    issues: list[CheckIssue],
    checks: list[CheckResult],
) -> None:
    entries = [
        ("<application>", path, route)
        for path, route in iter_contract_routes(
            application.routes, include_mounts=False
        )
        if isinstance(getattr(route, "original_route", route), Route)
    ]
    if prepared_router is not None:
        feature_routers = [
            (feature.name, router)
            for feature in features
            for router in feature.all_routers
        ]
        owners = [
            name
            for name, router in feature_routers
            for _, route in iter_contract_routes(router.routes, include_mounts=False)
            if isinstance(getattr(route, "original_route", route), Route)
        ]
        effective = [
            (path, route)
            for path, route in iter_contract_routes(
                prepared_router.routes, include_mounts=False
            )
            if isinstance(getattr(route, "original_route", route), Route)
        ]
        entries.extend(
            (owner, path, route)
            for owner, (path, route) in zip(owners, effective, strict=True)
        )
    installed = {
        (op.operation_id, op.path, op.methods): op.feature_name for op in known
    }
    seen: dict[_HttpDispatch, _HttpClaim] = {}
    failed = False
    for owner, path, route in entries:
        methods = tuple(sorted(route.methods or ()))
        identity = getattr(route, "operation_id", None) or getattr(
            route, "unique_id", None
        )
        owner = installed.get((identity, path, methods), owner)
        path_regex = route.path_regex or compile_path(route.path)[0]
        pattern = re.sub(r"\(\?P<[^>]+>", "(?:", path_regex.pattern)
        for method in methods:
            key = _HttpDispatch(method, pattern)
            previous = seen.get(key)
            if previous is not None:
                failed = True
                issues.append(
                    CheckIssue(
                        "canon.routing.E003",
                        f"Ambiguous HTTP route {method} {path}",
                        "Use distinct effective paths or HTTP methods; operation IDs do not change dispatch.",
                        feature_names=tuple(dict.fromkeys((previous.owner, owner))),
                        locations=(f"{method} {previous.path}", f"{method} {path}"),
                    )
                )
            else:
                seen[key] = _HttpClaim(owner, path)
    checks.append(CheckResult("http.paths", "failed" if failed else "passed"))


def run_feature_checks(
    features: tuple[Feature, ...],
    description: CompositionInfo,
    issues: list[CheckIssue],
    *,
    checks: list[CheckResult],
) -> None:
    for feature, info in zip(features, description.features, strict=True):
        for check in feature.checks:
            name = f"{feature.name}:{qualified_name(check)}"
            try:
                result: object = check(CheckContext(description, info))
                if iscoroutine(result):
                    result.close()
                    raise TypeError("checks must be synchronous")
                if not isinstance(result, (list, tuple)) or not all(
                    isinstance(issue, CheckIssue) for issue in result
                ):
                    raise TypeError("checks must return CheckIssue objects")
                findings: tuple[CheckIssue, ...] = tuple(result)
            except Exception:  # noqa: BLE001 -- one failing user check must not hide the remaining diagnostics
                issues.append(
                    CheckIssue(
                        "canon.checks.E001",
                        f"Feature check {name!r} did not complete",
                        "Fix the check function; it must return a finite sequence of CheckIssue objects.",
                        feature_names=(feature.name,),
                    )
                )
                checks.append(CheckResult(name, "incomplete"))
                continue
            issues.extend(
                replace(issue, feature_names=issue.feature_names or (feature.name,))
                for issue in findings
            )
            checks.append(
                CheckResult(
                    name,
                    "failed"
                    if any(issue.severity == "error" for issue in findings)
                    else "passed",
                )
            )


def raise_check_errors(report: CheckReport) -> None:
    if report.has_errors:
        raise FeatureConfigurationError(
            "\n".join(
                f"{issue.code}: {issue.message}\nHint: {issue.hint}"
                for issue in report.issues
                if issue.severity == "error"
            )
        )


def flatten_routers(features: tuple[Feature, ...]) -> tuple[APIRouter, ...]:
    return tuple(router for feature in features for router in feature.all_routers)


def flatten_provider_sources(
    features: tuple[Feature, ...],
) -> tuple[tuple[str, Provider | Callable[[], Provider]], ...]:
    return tuple(
        (feature.name, provider)
        for feature in features
        for provider in feature.providers
    )


def flatten_handlers(
    features: tuple[Feature, ...],
) -> tuple[tuple[type[Exception], ExceptionHandler], ...]:
    return tuple(
        pair for feature in features for pair in feature.exception_handlers.items()
    )


def reject_duplicate_contributions(
    features: tuple[Feature, ...], attribute: str, kind: str
) -> None:
    seen: dict[int, str] = {}
    for feature in features:
        values = getattr(feature, attribute)
        for value in values:
            previous = seen.get(id(value))
            if previous is not None:
                msg = (
                    f"features {previous!r} and {feature.name!r} contribute the "
                    f"same {kind} instance"
                )
                raise FeatureConfigurationError(msg)
            seen[id(value)] = feature.name


def materialize_providers(
    sources: tuple[tuple[str, Provider | Callable[[], Provider]], ...],
) -> tuple[MaterializedProvider, ...]:
    result: list[MaterializedProvider] = []
    for feature_name, source in sources:
        if isinstance(source, Provider):
            provider = source
        else:
            try:
                candidate: object = source()
            except Exception as error:
                msg = f"provider factory from feature {feature_name!r} failed"
                raise FeatureConfigurationError(msg) from error
            if not isinstance(candidate, Provider):
                msg = (
                    f"provider factory from feature {feature_name!r} returned "
                    f"{type(candidate).__name__}, expected Provider"
                )
                raise FeatureConfigurationError(msg)
            provider = candidate
        result.append(MaterializedProvider(feature_name, provider))
    return tuple(result)


def reject_duplicate_materialized_providers(
    providers: tuple[MaterializedProvider, ...],
) -> None:
    seen: dict[int, str] = {}
    for contribution in providers:
        previous = seen.get(id(contribution.provider))
        if previous is not None:
            msg = (
                f"provider sources from features {previous!r} and "
                f"{contribution.feature_name!r} produced the same Provider instance"
            )
            raise FeatureConfigurationError(msg)
        seen[id(contribution.provider)] = contribution.feature_name


def reject_shadowed_bindings(
    integration: Integration,
    contributed: tuple[Provider, ...],
    owners: dict[DependencyKey, str],
) -> None:
    claimant = f"integration {type(integration).__name__}"
    keys = tuple(key for provider in contributed for key in provided_keys(provider))
    for key in keys:
        if key in owners:
            raise IntegrationError(
                "canon.providers.E006",
                f"{owners[key]} binds {qualified_name(key.type_hint)}, which "
                f"{claimant} also binds",
                "Remove the duplicate binding or wrap the existing binding "
                "with a Dishka decorator in final_providers(). Declare integration bindings in "
                "providers() to make them replaceable with Composition.override(...).",
            )
    owners.update(dict.fromkeys(keys, claimant))


def reject_unmatched_overrides(
    providers: tuple[Provider, ...], overrides: tuple[Provider, ...]
) -> None:
    provided = {key for provider in providers for key in provided_keys(provider)}
    provided.update(scoped_factories(providers))
    for override in overrides:
        for key in provided_keys(override):
            if key not in provided:
                msg = (
                    f"override {type(override).__name__} provides "
                    f"{qualified_name(key.type_hint)}, which no feature provides"
                )
                raise FeatureConfigurationError(msg)


def provided_keys(provider: Provider) -> tuple[DependencyKey, ...]:
    keys = (
        *(factory.provides for factory in provider.factories),
        *(alias.provides for alias in provider.aliases),
        *(variable.provides for variable in provider.context_vars),
    )
    return tuple(key.with_component(provider.component) for key in keys)


def prepare_routers(
    routers: tuple[APIRouter, ...],
    router_factory: Callable[[], APIRouter] | None,
    validate_paths: Callable[[str], None],
) -> tuple[APIRouter, ...]:
    if router_factory is None:
        validate_paths("")
        return routers
    try:
        wrapper: object = router_factory()
    except Exception as error:
        msg = "router_factory failed"
        raise FeatureConfigurationError(msg) from error
    if not isinstance(wrapper, APIRouter):
        msg = f"router_factory returned {type(wrapper).__name__}, expected APIRouter"
        raise FeatureConfigurationError(msg)
    if wrapper.routes:
        msg = "router_factory must return a fresh APIRouter without routes"
        raise FeatureConfigurationError(msg)
    validate_paths(wrapper.prefix)
    try:
        for router in routers:
            wrapper.include_router(router)
    except Exception as error:
        msg = f"composition router failed to include feature routers: {error}"
        raise FeatureConfigurationError(msg) from error
    return (wrapper,)


def validate_handlers(app: FastAPI, features: tuple[Feature, ...]) -> None:
    seen: dict[type[Exception], str] = {}
    for feature in features:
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


def make_container(providers: tuple[Provider, ...]) -> AsyncContainer | None:
    if not providers:
        return None
    try:
        return make_async_container(*providers)
    except DishkaError as error:
        msg = f"invalid Dishka provider graph: {error}"
        raise FeatureConfigurationError(msg) from error


def validate_error_installation(
    app: FastAPI,
    validation_app: FastAPI,
    handlers: tuple[tuple[type[Exception], ExceptionHandler], ...],
    *,
    registry: ErrorRegistry | None,
    include_validation_error: bool,
    include_http_exceptions: bool,
    include_unhandled_error: bool,
) -> tuple[CheckIssue, ...]:
    if app.openapi_schema is not None:
        msg = "install features before generating or caching OpenAPI"
        raise FeatureConfigurationError(msg)
    validation_app.router.routes[:0] = app.router.routes
    installed_registry = installed_catalog(app)
    if isinstance(installed_registry, ErrorRegistry) and installed_registry is registry:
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
        if registry is not None:
            registry.install(
                validation_app,
                include_validation_error=include_validation_error,
                include_http_exceptions=include_http_exceptions,
                include_unhandled_error=include_unhandled_error,
            )
        else:
            install_openapi_contracts(validation_app)
        document = validation_app.openapi()
    except ErrorConfigurationError as error:
        raise FeatureConfigurationError(str(error)) from error
    return _raw_get_response_issues(validation_app, document)


def _raw_get_response_issues(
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


@dataclass(frozen=True, slots=True)
class _CheckStep:
    name: str
    action: Callable[[], None]
    prerequisites: tuple[str, ...] = ()
    code: str = ""
    hint: str = ""
    enabled: Callable[[], bool] = lambda: True


class _CheckComposition:
    def __init__(self, app: FastAPI | None, composition: CompositionConfig) -> None:
        self._app = app
        self.composition = composition
        self.issues: list[CheckIssue] = []
        self.checks: list[CheckResult] = []
        self._missing_dependencies: list[ModuleNotFoundError] = []
        self.routers: tuple[APIRouter, ...] | None = None
        self.registry: ErrorRegistry | None = None
        self.container: AsyncContainer | None = None
        self.description: CompositionInfo | None = None
        self.installers: list[Installer] = []
        self.schema: ValidatedSchema | None = None

    def __call__(self) -> Preparation:
        steps = (
            *self._preparation_steps(
                _CheckStep(
                    "http.routers",
                    self._prepare_routers,
                    code="canon.routing.E001",
                    hint="Contribute each router once and return a fresh empty application router.",
                ),
                _CheckStep(
                    "handlers",
                    self._handlers,
                    code="canon.handlers.E001",
                    hint="Keep one handler per exception across the application and its features.",
                ),
            ),
            _CheckStep(
                "integration.routes",
                self._integration_routes,
                ("http.routers", "providers"),
            ),
            *(
                _CheckStep(
                    f"integration.{type(integration).__name__}",
                    partial(self._prepare_integration, integration),
                    ("http.routers", "providers"),
                    code="canon.integrations.E002",
                    hint="Check the integration options and the routes and services it depends on.",
                    enabled=lambda: not self._missing_dependencies,
                )
                for integration in self.composition.integrations.enabled
            ),
            _CheckStep(
                "http.description",
                self._describe,
                ("http.routers", "errors", "handlers"),
                code="canon.description.E001",
                hint="Ensure declared HTTP errors are present in the composed catalog.",
            ),
            _CheckStep(
                "http.operation_ids", self._operation_ids, ("http.description",)
            ),
            _CheckStep("http.paths", self._http_paths, ("http.description",)),
            _CheckStep(
                "http.endpoint_dependencies",
                self._http_dependencies,
                ("http.description", "providers"),
            ),
            _CheckStep(
                "feature.lifespan_dependencies",
                self._lifespan_dependencies,
                ("providers",),
            ),
            _CheckStep(
                "middleware.dependencies",
                self._middleware_dependencies,
                ("providers",),
                code="canon.providers.E007",
                hint="Pass each constructor argument once and bind injected services at APP scope.",
            ),
            _CheckStep(
                "http.contracts",
                self._contracts,
                ("http.description", "http.operation_ids", "http.paths"),
                code="canon.contracts.E001",
                hint="Match route response contracts to the composed error catalog.",
            ),
        )
        self._run_steps(steps)
        if self.description is not None:
            run_feature_checks(
                self.composition.all_features,
                self.description,
                self.issues,
                checks=self.checks,
            )
        elif any(feature.checks for feature in self.composition.all_features):
            self.checks.append(CheckResult("feature.checks", "skipped"))
        return self._preparation()

    @property
    def app(self) -> FastAPI:
        if self._app is None:
            raise RuntimeError("HTTP checks require an application")
        return self._app

    def provider_graph(self) -> Preparation:
        self._run_steps(self._preparation_steps())
        return self._preparation()

    def _preparation_steps(self, *http_steps: _CheckStep) -> tuple[_CheckStep, ...]:
        return (
            _CheckStep(
                "installation",
                self._runtime_options,
                code="canon.composition.E001",
                hint="Install before startup and OpenAPI generation; check integration options.",
            ),
            *http_steps,
            _CheckStep(
                "errors",
                self._prepare_errors,
                code="canon.errors.E001",
                hint="Use compatible error definitions and one explicit application type base.",
            ),
            _CheckStep(
                "providers",
                self._providers,
                code="canon.providers.E001",
                hint="Check the named provider sources and supply the missing Dishka bindings.",
            ),
        )

    def _run_steps(self, steps: tuple[_CheckStep, ...]) -> None:
        passed: set[str] = set()
        for step in steps:
            if not step.enabled():
                continue
            if not all(name in passed for name in step.prerequisites):
                self.checks.append(CheckResult(step.name, "skipped"))
                continue
            before = len(self.checks)
            try:
                step.action()
            except (ErrorConfigurationError, ModuleNotFoundError) as error:
                self._record_failure(step, error)
            else:
                results = self.checks[before:]
                if not results:
                    self.checks.append(CheckResult(step.name, "passed"))
                if all(result.status == "passed" for result in results):
                    passed.add(step.name)

    def _preparation(self) -> Preparation:
        return Preparation(
            CheckReport(tuple(self.issues), tuple(self.checks)),
            self.routers or (),
            self.registry,
            self.container,
            self.description,
            self._missing_dependencies[0] if self._missing_dependencies else None,
            tuple(self.installers),
            self.schema,
        )

    def _record_failure(
        self, step: _CheckStep, error: ErrorConfigurationError | ModuleNotFoundError
    ) -> None:
        if isinstance(error, ModuleNotFoundError):
            self._missing_dependencies.append(error)
        participants = {
            "providers": tuple(
                f.name
                for f in self.composition.all_features
                if f.providers or f.integrations.parts
            ),
            "handlers": tuple(
                f.name for f in self.composition.all_features if f.exception_handlers
            ),
            "http.routers": tuple(
                f.name for f in self.composition.all_features if f.all_routers
            ),
            "errors": tuple(
                f.name
                for f in self.composition.all_features
                if (registry := f.error_registry) is not None and registry.errors
            ),
        }
        issue = (
            error.issue
            if isinstance(error, WebSocketPathError)
            else CheckIssue(
                error.code if isinstance(error, IntegrationError) else step.code,
                str(error),
                error.hint if isinstance(error, IntegrationError) else step.hint,
                feature_names=participants.get(
                    step.name, tuple(f.name for f in self.composition.all_features)
                ),
                locations=tuple(
                    qualified_name(p)
                    for f in self.composition.all_features
                    for p in f.providers
                )
                if step.name == "providers"
                else (),
            )
        )
        self.issues.append(issue)
        self.checks.append(CheckResult(step.name, "failed"))

    def _runtime_options(self) -> None:
        validate_runtime_options(self._app, self.composition)

    def _prepare_routers(self) -> None:
        self.routers = prepare_feature_routers(self.app, self.composition)

    def _handlers(self) -> None:
        validate_handlers(self.app, self.composition.all_features)

    def _prepare_errors(self) -> None:
        self.registry = prepare_registry(self._app, self.composition, self.routers)

    def _providers(self) -> None:
        reject_duplicate_contributions(
            self.composition.all_features, "background", "background group"
        )
        routers = (
            self.routers
            if self.routers is not None
            else flatten_routers(self.composition.all_features)
        )
        if self._app is not None:
            routers = (self.app.router, *routers)
        identities: set[type] = set()
        for feature in self.composition.all_features:
            for part in feature.integrations.parts:
                if isinstance(part, IntegrationRoute):
                    identities.update(
                        _verified_types(getattr(part, "dependencies", ()))
                    )
        if (root := self._root_router) is not None:
            identities.update(_verified_types(root.dependencies))
        for router in routers:
            for _, route in iter_contract_routes(router.routes, include_mounts=False):
                identities.update(_verified_types(getattr(route, "dependencies", ())))
                integration = attached_route(getattr(route, "endpoint", None))
                identities.update(getattr(integration, "identities", ()))
        self.identities = frozenset(identities)
        container = prepare_container(self.composition, self.registry, self.identities)
        plan = background_plan(self.composition)
        plan.validate(container)
        if (
            container is not None
            and self._app is not None
            and self._app.middleware_stack is not None
        ):
            raise FeatureConfigurationError(
                "features with providers must be installed before the app starts"
            )
        self.container = container

    def _integration_routes(self) -> None:
        app = self.app
        container = self.container
        entries = [
            ("<application>", path, route)
            for path, route in iter_contract_routes(
                app.router.routes, include_mounts=False
            )
            if attached_route(getattr(route, "endpoint", None)) is not None
        ]
        feature_routers = [
            (feature.name, router)
            for feature in self.composition.all_features
            for router in feature.all_routers
        ]
        owners = [
            name
            for name, router in feature_routers
            for _, route in iter_contract_routes(router.routes, include_mounts=False)
            if attached_route(getattr(route, "endpoint", None)) is not None
        ]
        if owners:
            wrapper = APIRouter(prefix=app.router.prefix)
            for router in self._require_routers():
                wrapper.include_router(router)
            effective = [
                (path, route)
                for path, route in iter_contract_routes(
                    wrapper.routes, include_mounts=False
                )
                if attached_route(getattr(route, "endpoint", None)) is not None
            ]
            entries.extend(
                (owner, path, mounted)
                for owner, (path, mounted) in zip(owners, effective, strict=True)
            )
        entries.extend(
            (feature.name, getattr(part, "path", ""), part)
            for feature in self.composition.all_features
            for part in feature.integrations.parts
            if isinstance(part, IntegrationRoute)
        )
        external = self._uses_external_container()
        root = self._root_router
        inherited = root.dependencies if root is not None else ()
        enabled: dict[object, Integration] = {
            type(item): item for item in self.composition.integrations.enabled
        }
        for owner, path, mounted in entries:
            dependencies = getattr(mounted, "dependencies", ())
            if isinstance(mounted, IntegrationRoute):
                dependencies = (*inherited, *dependencies)
            route = (
                mounted
                if isinstance(mounted, IntegrationRoute)
                else attached_route(mounted.endpoint)
            )
            assert route is not None
            route.check(
                RouteContext(
                    feature=owner,
                    path=path,
                    container=container,
                    external_container=external,
                    available=partial(self._available, _verified_types(dependencies)),
                    dependencies=dependencies,
                    integration=enabled.get(getattr(mounted, "integration", None)),
                    _issues=self.issues,
                    _checks=self.checks,
                )
            )

    def _prepare_integration(self, integration: Integration) -> None:
        installer = integration.prepare(
            IntegrationContext(
                app=self.app,
                parts=integration_parts(self.composition, integration),
                routers=self._require_routers(),
                container=self.container,
                root_router=self._root_router,
                service=self.composition.service,
            )
        )
        if installer is not None:
            self.installers.append(installer)

    @cached_property
    def _validation_app(self) -> FastAPI:
        application = self.app.router
        if self._can_reuse_schema:
            validation = copy(self.app)
            validation.state = State()
            validation.exception_handlers = self.app.exception_handlers.copy()
            validation.router = copy(application)
            validation.router.routes = []
            validation.router.on_startup = []
            validation.router.on_shutdown = []
        else:
            validation = FastAPI(
                openapi_url=None,
                dependencies=list(application.dependencies),
                generate_unique_id_function=application.generate_unique_id_function,
                default_response_class=application.default_response_class,
                responses=application.responses,
                include_in_schema=application.include_in_schema,
            )
            validation.router.prefix = application.prefix
        for router in self._require_routers():
            validation.include_router(router)
        return validation

    @cached_property
    def _can_reuse_schema(self) -> bool:
        if self.container is not None or self.installers:
            return False
        if any(feature.checks for feature in self.composition.all_features):
            return False
        return (
            type(self.app) is FastAPI
            and type(self.app.router) is APIRouter
            and "openapi" not in vars(self.app)
            and "include_router" not in vars(self.app)
            and "include_router" not in vars(self.app.router)
        )

    def _describe(self) -> None:
        self.description = describe_composition(
            tuple(
                FeatureSource(
                    f.name, f.all_routers, tuple(qualified_name(p) for p in f.providers)
                )
                for f in self.composition.all_features
            ),
            self._validation_app.router,
            self.registry,
            application_router=self.app.router,
            service=self.composition.service,
        )

    def _operation_ids(self) -> None:
        description = self._require_description()
        check_operations(
            (*operation_headers(self.app.router), *description.operations),
            self.issues,
            self.checks,
        )

    def _http_paths(self) -> None:
        check_http_paths(
            self.app.router,
            self._validation_app.router,
            self.composition.all_features,
            known=(),
            issues=self.issues,
            checks=self.checks,
        )

    def _http_dependencies(self) -> None:
        description = self._require_description()
        entries = [
            ("<application>", route.path, route)
            for route in http_routes(self.app.router)
        ]
        prepared = (
            route for router in self._require_routers() for route in http_routes(router)
        )
        entries.extend(
            (operation.feature_name, operation.path, route)
            for route, operation in zip(prepared, description.operations, strict=True)
        )
        external = self._uses_external_container()
        for owner, path, route in entries:
            original = route.original_route
            name = (
                f"http.endpoint_dependencies:{owner}:{'|'.join(route.methods)}:{path}"
            )
            if type(original) not in (InjectedRoute, DishkaRoute, APIRoute):
                self.checks.append(CheckResult(name, "skipped"))
                continue
            if type(original) is APIRoute and not (
                is_dishka_injected(original.endpoint)
                or hasattr(original.endpoint, "__canon_http_dependency_roots__")
            ):
                continue
            provenance = route_provenance(route.openapi_extra)
            endpoint = (
                provenance.endpoint if provenance is not None else original.endpoint
            )
            try:
                dependencies = endpoint_dependencies(endpoint)
            except Exception:  # noqa: BLE001 -- user endpoint wrappers may fail during inspection
                self.issues.append(
                    CheckIssue(
                        "canon.providers.E003",
                        f"HTTP endpoint dependencies at {path!r} could not be inspected",
                        "Check endpoint injection annotations and wrapper metadata.",
                        feature_names=(owner,),
                        locations=(f"{'|'.join(route.methods)} {path}",),
                    )
                )
                self.checks.append(CheckResult(name, "incomplete"))
                continue
            nested = nested_injections(route.dependant)
            if (dependencies or nested) and external:
                self.checks.append(CheckResult(name, "skipped"))
                continue
            stream = bool(
                route.openapi_extra and "x-canon-stream" in route.openapi_extra
            )
            scope = Scope.APP if stream else Scope.REQUEST
            available = partial(self._available, _verified_types(route.dependencies))
            missing = [key for key in dependencies if not available(key, scope)] + [
                key
                for key in nested
                if key not in dependencies and not available(key, Scope.REQUEST)
            ]
            for key in missing:
                qualified = qualified_name(key.type_hint)
                self.issues.append(
                    CheckIssue(
                        "canon.providers.E003",
                        f"{'SSE' if stream else 'HTTP'} endpoint {path!r} injects {qualified} without a binding available through {scope.name} scope (component {key.component!r})",
                        "Use APP services or an APP-scoped ServiceScope factory for stream work; HTTP REQUEST resources close before streaming."
                        if stream
                        else "Register this endpoint service and component in a feature provider at APP/SESSION/REQUEST scope.",
                        feature_names=(owner,),
                        locations=(f"{'|'.join(route.methods)} {path}", qualified),
                    )
                )
            self.checks.append(CheckResult(name, "failed" if missing else "passed"))

    def _available(
        self, verified: frozenset[type], key: DependencyKey, through: Scope
    ) -> bool:
        if key.component == DEFAULT_COMPONENT and key.type_hint in self.identities:
            return key.type_hint in verified
        return dependency_available(self.container, key, through)

    def _lifespan_dependencies(self) -> None:
        external = self._uses_external_container()
        for feature in self.composition.all_features:
            if feature.lifespan is None:
                continue
            injection = lifespan_injection(feature.lifespan, feature_name=feature.name)
            if not injection.dependencies:
                continue
            name = f"feature.lifespan_dependencies:{feature.name}"
            if external:
                self.checks.append(CheckResult(name, "skipped"))
                continue
            missing = [
                dependency
                for _, dependency in injection.dependencies
                if not dependency_available(
                    self.container,
                    DependencyKey(dependency, DEFAULT_COMPONENT),
                    Scope.APP,
                )
            ]
            for dependency in missing:
                qualified = qualified_name(dependency)
                self.issues.append(
                    CheckIssue(
                        "canon.providers.E005",
                        f"Feature {feature.name!r} lifespan injects {qualified} without an APP-scope binding",
                        "Register this service at APP scope, or inject an APP-scoped ServiceScope factory for short REQUEST work.",
                        feature_names=(feature.name,),
                        locations=(qualified_name(feature.lifespan), qualified),
                    )
                )
            self.checks.append(CheckResult(name, "failed" if missing else "passed"))

    def _middleware_dependencies(self) -> None:
        middleware = (*self.composition.outer_middleware, *self.composition.middleware)
        external = self._uses_external_container()
        for declared in middleware:
            dependencies = middleware_dependencies(declared)
            if not dependencies:
                continue
            owner = qualified_name(declared.cls)
            name = f"middleware.dependencies:{owner}"
            if external:
                self.checks.append(CheckResult(name, "skipped"))
                continue
            missing = [
                dependency
                for _, dependency in dependencies
                if not dependency_available(
                    self.container,
                    DependencyKey(dependency, DEFAULT_COMPONENT),
                    Scope.APP,
                )
            ]
            for dependency in missing:
                qualified = qualified_name(dependency)
                self.issues.append(
                    CheckIssue(
                        "canon.providers.E007",
                        f"Middleware {owner} injects {qualified} without an APP-scope binding",
                        "Register this service at APP scope, or inject an APP-scoped ServiceScope factory for short REQUEST work.",
                        locations=(owner, qualified),
                    )
                )
            self.checks.append(CheckResult(name, "failed" if missing else "passed"))

    def _uses_external_container(self) -> bool:
        return (
            self.container is None
            and getattr(self.app.state, "dishka_container", None) is not None
        )

    def _contracts(self) -> None:
        options = self.composition.errors
        findings = validate_error_installation(
            self.app,
            self._validation_app,
            flatten_handlers(self.composition.all_features),
            registry=self.registry,
            include_validation_error=options.include_validation_error,
            include_http_exceptions=options.include_http_exceptions,
            include_unhandled_error=options.include_unhandled_error,
        )
        self.issues.extend(findings)
        document = self._validation_app.openapi_schema
        if self._can_reuse_schema and document is not None:
            self.schema = ValidatedSchema(
                document, operation_headers(self._validation_app.router)
            )

    @property
    def _root_router(self) -> APIRouter | None:
        if self.composition.router_factory is None or not self.routers:
            return None
        return self.routers[0]

    def _require_routers(self) -> tuple[APIRouter, ...]:
        if self.routers is None:
            raise RuntimeError("Composition checks require prepared routers")
        return self.routers

    def _require_description(self) -> CompositionInfo:
        if self.description is None:
            raise RuntimeError("Composition checks require a description")
        return self.description


class _WebSocketClaim(NamedTuple):
    owner: str
    location: str
    name: str


class _HttpDispatch(NamedTuple):
    method: str
    pattern: str


class _HttpClaim(NamedTuple):
    owner: str
    path: str


def _verified_types(dependencies: Sequence[RouteDependency]) -> frozenset[type]:
    return frozenset(
        dependency.identity
        for dependency in dependencies
        if isinstance(dependency, AuthenticationDependency)
    )
