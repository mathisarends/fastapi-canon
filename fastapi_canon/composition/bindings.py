from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from inspect import unwrap
from typing import Any, NamedTuple

from dishka import DEFAULT_COMPONENT, AsyncContainer, DependencyKey, Scope
from dishka.integrations.base import is_dishka_injected
from dishka.integrations.fastapi import DishkaRoute
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from starlette.middleware import Middleware

from fastapi_canon.dependency_graph import DependencyNode
from fastapi_canon.diagnostics import (
    CheckIssue,
    CheckReport,
    CheckResult,
    CompositionInfo,
    qualified_name,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import EXTERNAL_CONTAINER, CheckLog
from fastapi_canon.integrations.dishka import dependency_available
from fastapi_canon.references import FieldRef
from fastapi_canon.routing import (
    injected_resolver_dependency,
    route_provenance,
    supplied_types,
)
from fastapi_canon.routing.injected_route import InjectedRoute, endpoint_dependencies
from fastapi_canon.traversal import route_node

from .environment import validate_references
from .lifespans import FeatureLifespan, read_signature
from .middleware import middleware_dependencies, middleware_references
from .operations import APPLICATION, HttpRoute, http_routes
from .scopes import background_dependency_available

ENDPOINT_DEPENDENCIES = "providers.http"


class Availability:
    def __init__(
        self, container: AsyncContainer | None, gate_types: frozenset[type]
    ) -> None:
        self._container = container
        self._gate_types = gate_types

    def __call__(
        self, supplied: frozenset[type], key: DependencyKey, through: Scope
    ) -> bool:
        if key.component == DEFAULT_COMPONENT and key.type_hint in self._gate_types:
            return key.type_hint in supplied
        return dependency_available(self._container, key, through)


def check_http_dependencies(
    app: FastAPI,
    routers: tuple[APIRouter, ...],
    description: CompositionInfo,
    *,
    external: bool,
    available: Availability,
    log: CheckLog,
) -> None:
    entries = [
        _Endpoint(APPLICATION, route.path, route) for route in http_routes(app.router)
    ]
    prepared: list[HttpRoute] = []
    for router in routers:
        prepared.extend(http_routes(router))
    entries.extend(
        _Endpoint(operation.feature_name, operation.path, route)
        for route, operation in zip(prepared, description.operations, strict=True)
    )
    _check_endpoints(entries, external=external, available=available, log=log)


def check_installed_dependencies(
    app: FastAPI,
    description: CompositionInfo,
    *,
    container: AsyncContainer | None,
    gate_types: frozenset[type],
) -> CheckReport:
    owners = {
        (op.operation_id, op.path, op.methods): op.feature_name
        for op in description.operations
    }
    issues: list[CheckIssue] = []
    results: list[CheckResult] = []
    entries = [
        _Endpoint(
            owners.get(
                (route.operation_id or route.unique_id, route.path, route.methods),
                APPLICATION,
            ),
            route.path,
            route,
        )
        for route in http_routes(app.router)
    ]
    _check_endpoints(
        entries,
        external=uses_external_container(app, container),
        available=Availability(container, gate_types),
        log=CheckLog(issues, results),
    )
    if not results:
        results.append(CheckResult(ENDPOINT_DEPENDENCIES, "passed"))
    return CheckReport(tuple(issues), tuple(results))


def check_lifespan_dependencies(
    lifespans: Sequence[FeatureLifespan],
    container: AsyncContainer | None,
    *,
    external: bool,
    log: CheckLog,
) -> None:
    for lifespan in lifespans:
        injection = lifespan.injection
        if not injection.dependencies:
            continue
        name = lifespan.check_name
        if external:
            log.record(CheckResult(name, "skipped", EXTERNAL_CONTAINER))
            continue
        missing = [
            dependency
            for _, dependency in injection.dependencies
            if not dependency_available(
                container,
                DependencyKey(dependency, DEFAULT_COMPONENT),
                Scope.APP,
            )
        ]
        for dependency in missing:
            log.report(_unbound_lifespan(lifespan, dependency))
        log.record(CheckResult(name, "failed" if missing else "passed"))


def check_process_lifespans(
    lifespans: Sequence[FeatureLifespan],
    container: AsyncContainer | None,
    *,
    log: CheckLog,
) -> None:
    for lifespan in lifespans:
        injection = lifespan.injection
        issues = [
            _unbound_lifespan(lifespan, dependency)
            for _, dependency in injection.dependencies
            if not background_dependency_available(
                container, DependencyKey(dependency, DEFAULT_COMPONENT), Scope.APP
            )
        ]
        try:
            read_signature(lifespan.target).bind(**dict(injection.dependencies))
        except TypeError as error:
            issues.append(
                CheckIssue(
                    "canon.providers.E005",
                    (
                        f"Feature {lifespan.feature!r} lifespan takes a FastAPI "
                        f"application, which a Worker does not provide: {error}"
                    ),
                    "Accept only Inject[...] services, or no parameters.",
                    feature_names=(lifespan.feature,),
                    locations=(qualified_name(lifespan.target),),
                )
            )
        for issue in issues:
            log.report(issue)
        name = lifespan.check_name
        log.record(CheckResult(name, "failed" if issues else "passed"))


def check_middleware_dependencies(
    middleware: Sequence[Middleware],
    container: AsyncContainer | None,
    *,
    external: bool,
    log: CheckLog,
) -> None:
    for declared in middleware:
        dependencies = middleware_dependencies(declared)
        references = middleware_references(declared)
        if not dependencies and not references:
            continue
        owner = qualified_name(declared.cls)
        name = f"providers.middleware:{owner}"
        if external:
            log.record(CheckResult(name, "skipped", EXTERNAL_CONTAINER))
            continue
        missing = [
            dependency
            for _, dependency in dependencies
            if not dependency_available(
                container,
                DependencyKey(dependency, DEFAULT_COMPONENT),
                Scope.APP,
            )
        ]
        for dependency in missing:
            qualified = qualified_name(dependency)
            log.report(
                CheckIssue(
                    "canon.providers.E007",
                    (
                        f"Middleware {owner} injects {qualified} without an APP-scope "
                        "binding"
                    ),
                    (
                        "Register this service at APP scope or use Inject[Scoped[T]] "
                        "and open a short REQUEST scope with .open()."
                    ),
                    locations=(owner, qualified),
                )
            )
        unavailable = [
            _unavailable_reference(argument, error, owner)
            for argument, field in references
            if (error := _reference_error(container, field)) is not None
        ]
        for issue in unavailable:
            log.report(issue)
        log.record(CheckResult(name, "failed" if missing or unavailable else "passed"))


def uses_external_container(app: FastAPI, container: AsyncContainer | None) -> bool:
    return (
        container is None and getattr(app.state, "dishka_container", None) is not None
    )


def websocket_injections(route: Any) -> tuple[DependencyKey, ...]:
    injected = nested_injections(route_node(route))
    if is_dishka_injected(route.endpoint):
        injected = (*endpoint_dependencies(route.endpoint), *injected)
    return tuple(dict.fromkeys(injected))


def nested_injections(root: DependencyNode | None) -> tuple[DependencyKey, ...]:
    pending = list(root.children) if root is not None else []
    keys: list[DependencyKey] = []
    while pending:
        current = pending.pop(0)
        service = injected_resolver_dependency(current.call)
        if service is not None:
            keys.append(DependencyKey(service, DEFAULT_COMPONENT))
        pending.extend(current.children)
    return tuple(dict.fromkeys(keys))


def _reference_error(container: AsyncContainer | None, field: FieldRef) -> str | None:
    try:
        validate_references(container, (field,))
    except FeatureConfigurationError as error:
        return str(error)
    return None


def _unavailable_reference(argument: str, error: str, owner: str) -> CheckIssue:
    return CheckIssue(
        "canon.providers.E007",
        f"{argument}: {error}",
        "Provide the settings class with a synchronous APP provider.",
        locations=(owner,),
    )


def _unbound_lifespan(lifespan: FeatureLifespan, dependency: object) -> CheckIssue:
    qualified = qualified_name(dependency)
    return CheckIssue(
        "canon.providers.E005",
        (
            f"Feature {lifespan.feature!r} lifespan injects {qualified} "
            "without an APP-scope binding"
        ),
        (
            "Register this service at APP scope or use Inject[Scoped[T]] "
            "and open a short REQUEST scope with .open()."
        ),
        feature_names=(lifespan.feature,),
        locations=(qualified_name(lifespan.target), qualified),
    )


class _Endpoint(NamedTuple):
    owner: str
    path: str
    route: HttpRoute


def _check_endpoints(
    entries: Sequence[_Endpoint],
    *,
    external: bool,
    available: Availability,
    log: CheckLog,
) -> None:
    for owner, path, route in entries:
        original = route.original_route
        name = f"{ENDPOINT_DEPENDENCIES}:{owner}:{'|'.join(route.methods)}:{path}"
        custom = type(original) not in (InjectedRoute, DishkaRoute, APIRoute)
        injected = (
            isinstance(original, (InjectedRoute, DishkaRoute))
            or is_dishka_injected(original.endpoint)
            or hasattr(original.endpoint, "__canon_http_dependency_roots__")
        )
        nested = nested_injections(route.graph)
        if not (custom or injected or nested):
            continue
        provenance = route_provenance(route.openapi_extra)
        endpoint = provenance.endpoint if provenance is not None else original.endpoint
        if custom and not injected:
            endpoint = unwrap(endpoint)
        try:
            dependencies = endpoint_dependencies(endpoint) if custom or injected else ()
        except Exception as error:  # noqa: BLE001 -- user endpoint wrappers may fail during inspection
            if custom:
                reason = (
                    f"The dependencies of {qualified_name(type(original))} could not "
                    f"be inspected ({type(error).__name__})"
                )
                log.record(CheckResult(name, "skipped", reason))
                continue
            log.report(
                CheckIssue(
                    "canon.providers.E003",
                    (
                        f"HTTP endpoint dependencies at {path!r} could not be "
                        f"inspected ({type(error).__name__})"
                    ),
                    "Check endpoint injection annotations and wrapper metadata.",
                    feature_names=(owner,),
                    locations=(f"{'|'.join(route.methods)} {path}",),
                )
            )
            log.record(CheckResult(name, "incomplete"))
            continue
        if not (dependencies or nested):
            if not custom:
                log.record(CheckResult(name, "passed"))
            continue
        own_injection = not injected and any(key not in nested for key in dependencies)
        if external or own_injection:
            reason = (
                EXTERNAL_CONTAINER
                if external
                else f"{qualified_name(type(original))} resolves these dependencies "
                "itself"
            )
            log.record(CheckResult(name, "skipped", reason))
            continue
        stream = bool(route.openapi_extra and "x-canon-stream" in route.openapi_extra)
        scope = Scope.APP if stream else Scope.REQUEST
        supplied = supplied_types(route.dependencies, operation=path)
        resolvable = partial(available, supplied)
        missing = [key for key in dependencies if not resolvable(key, scope)] + [
            key
            for key in nested
            if key not in dependencies and not resolvable(key, Scope.REQUEST)
        ]
        repair = (
            (
                "HTTP REQUEST resources close before streaming. Use APP services "
                "or Inject[Scoped[T]] and call .open() inside the stream."
            )
            if stream
            else (
                "Register this endpoint service and component in a feature provider "
                "at APP/SESSION/REQUEST scope."
            )
        )
        for key in missing:
            qualified = qualified_name(key.type_hint)
            log.report(
                CheckIssue(
                    "canon.providers.E003",
                    (
                        f"{'SSE' if stream else 'HTTP'} endpoint {path!r} injects "
                        f"{qualified} without a binding available through "
                        f"{scope.name} scope (component {key.component!r})"
                    ),
                    repair,
                    feature_names=(owner,),
                    locations=(f"{'|'.join(route.methods)} {path}", qualified),
                )
            )
        log.record(CheckResult(name, "failed" if missing else "passed"))
