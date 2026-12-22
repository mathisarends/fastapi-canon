from __future__ import annotations

from collections.abc import Sequence
from functools import partial

from dishka import DEFAULT_COMPONENT, AsyncContainer, DependencyKey, Scope
from dishka.integrations.base import is_dishka_injected
from dishka.integrations.fastapi import DishkaRoute
from fastapi import APIRouter, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from starlette.middleware import Middleware

from fastapi_canon.diagnostics import (
    CheckIssue,
    CheckResult,
    CompositionInfo,
    qualified_name,
)
from fastapi_canon.integration import CheckLog
from fastapi_canon.routing import (
    AuthenticationDependency,
    RouteDependency,
    injected_resolver_dependency,
    route_provenance,
)
from fastapi_canon.routing.injected_route import InjectedRoute, endpoint_dependencies

from .introspection import HttpRoute, http_routes
from .lifespans import DeclaredLifespan, lifespan_injection
from .middleware import middleware_dependencies
from .scopes import dependency_available


class Availability:
    def __init__(
        self, container: AsyncContainer | None, identities: frozenset[type]
    ) -> None:
        self._container = container
        self._identities = identities

    def __call__(
        self, verified: frozenset[type], key: DependencyKey, through: Scope
    ) -> bool:
        if key.component == DEFAULT_COMPONENT and key.type_hint in self._identities:
            return key.type_hint in verified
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
        ("<application>", route.path, route) for route in http_routes(app.router)
    ]
    prepared: list[HttpRoute] = []
    for router in routers:
        prepared.extend(http_routes(router))
    entries.extend(
        (operation.feature_name, operation.path, route)
        for route, operation in zip(prepared, description.operations, strict=True)
    )
    for owner, path, route in entries:
        original = route.original_route
        name = f"http.endpoint_dependencies:{owner}:{'|'.join(route.methods)}:{path}"
        if type(original) not in (InjectedRoute, DishkaRoute, APIRoute):
            log.record(CheckResult(name, "skipped"))
            continue
        if type(original) is APIRoute and not (
            is_dishka_injected(original.endpoint)
            or hasattr(original.endpoint, "__canon_http_dependency_roots__")
        ):
            continue
        provenance = route_provenance(route.openapi_extra)
        endpoint = provenance.endpoint if provenance is not None else original.endpoint
        try:
            dependencies = endpoint_dependencies(endpoint)
        except Exception:  # noqa: BLE001 -- user endpoint wrappers may fail during inspection
            log.report(
                CheckIssue(
                    "canon.providers.E003",
                    f"HTTP endpoint dependencies at {path!r} could not be inspected",
                    "Check endpoint injection annotations and wrapper metadata.",
                    feature_names=(owner,),
                    locations=(f"{'|'.join(route.methods)} {path}",),
                )
            )
            log.record(CheckResult(name, "incomplete"))
            continue
        nested = nested_injections(route.dependant)
        if (dependencies or nested) and external:
            log.record(CheckResult(name, "skipped"))
            continue
        stream = bool(route.openapi_extra and "x-canon-stream" in route.openapi_extra)
        scope = Scope.APP if stream else Scope.REQUEST
        resolvable = partial(available, verified_types(route.dependencies))
        missing = [key for key in dependencies if not resolvable(key, scope)] + [
            key
            for key in nested
            if key not in dependencies and not resolvable(key, Scope.REQUEST)
        ]
        for key in missing:
            qualified = qualified_name(key.type_hint)
            log.report(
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
        log.record(CheckResult(name, "failed" if missing else "passed"))


def check_lifespan_dependencies(
    lifespans: Sequence[tuple[str, DeclaredLifespan]],
    container: AsyncContainer | None,
    *,
    external: bool,
    log: CheckLog,
) -> None:
    for feature_name, lifespan in lifespans:
        injection = lifespan_injection(lifespan, feature_name=feature_name)
        if not injection.dependencies:
            continue
        name = f"feature.lifespan_dependencies:{feature_name}"
        if external:
            log.record(CheckResult(name, "skipped"))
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
            qualified = qualified_name(dependency)
            log.report(
                CheckIssue(
                    "canon.providers.E005",
                    f"Feature {feature_name!r} lifespan injects {qualified} without an APP-scope binding",
                    "Register this service at APP scope, or inject an APP-scoped ServiceScope factory for short REQUEST work.",
                    feature_names=(feature_name,),
                    locations=(qualified_name(lifespan), qualified),
                )
            )
        log.record(CheckResult(name, "failed" if missing else "passed"))


def check_middleware_dependencies(
    middleware: Sequence[Middleware],
    container: AsyncContainer | None,
    *,
    external: bool,
    log: CheckLog,
) -> None:
    for declared in middleware:
        dependencies = middleware_dependencies(declared)
        if not dependencies:
            continue
        owner = qualified_name(declared.cls)
        name = f"middleware.dependencies:{owner}"
        if external:
            log.record(CheckResult(name, "skipped"))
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
                    f"Middleware {owner} injects {qualified} without an APP-scope binding",
                    "Register this service at APP scope, or inject an APP-scoped ServiceScope factory for short REQUEST work.",
                    locations=(owner, qualified),
                )
            )
        log.record(CheckResult(name, "failed" if missing else "passed"))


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


def verified_types(dependencies: Sequence[RouteDependency]) -> frozenset[type]:
    return frozenset(
        dependency.identity
        for dependency in dependencies
        if isinstance(dependency, AuthenticationDependency)
    )
