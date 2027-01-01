from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple

from fastapi import APIRouter
from fastapi.routing import APIRoute
from starlette.routing import WebSocketRoute
from starlette.types import Scope

from fastapi_canon.dependency_graph import DependencyNode
from fastapi_canon.diagnostics import (
    DependencyInfo,
    ErrorInfo,
    OperationInfo,
    qualified_name,
)
from fastapi_canon.error import AnyError
from fastapi_canon.error.contracts import (
    ErrorCatalog,
    contracts_from_responses,
    errors_by_identity,
    undeclared_error,
)
from fastapi_canon.error.openapi import inherited_contract
from fastapi_canon.integrations.base import attached_route
from fastapi_canon.routing import (
    AdmissionDependency,
    GateStep,
    HttpRouter,
    RouteDependency,
    gate_errors,
    gate_names,
    handshake_declares,
    inherited_namespace,
    injected_resolver_dependency,
    is_public,
    is_public_marker,
    route_provenance,
)
from fastapi_canon.routing.application_gate import takes_application_gate
from fastapi_canon.traversal import iter_contract_routes, matched_route, route_node

from .scopes import http_request_scope

APPLICATION = "<application>"


@dataclass(frozen=True, slots=True)
class HttpRoute:
    path: str
    operation_id: str | None
    unique_id: str
    methods: tuple[str, ...]
    include_in_schema: bool
    # smelt: ignore[typing/untyped-dict-field] -- FastAPI route responses
    responses: Mapping[str, Any]
    dependencies: tuple[RouteDependency, ...]
    graph: DependencyNode | None
    # smelt: ignore[typing/untyped-dict-field] -- FastAPI route openapi_extra
    openapi_extra: Mapping[str, Any] | None
    original_route: APIRoute
    callbacks: tuple[object, ...] = ()


class SourceRoute(NamedTuple):
    feature: str
    router: APIRouter
    route: HttpRoute


def http_routes(router: APIRouter) -> Iterator[HttpRoute]:
    for path, route in iter_contract_routes(router.routes, include_mounts=False):
        original = getattr(route, "original_route", route)
        if isinstance(original, APIRoute):
            yield HttpRoute(
                path,
                route.operation_id,
                route.unique_id,
                tuple(sorted(route.methods)),
                route.include_in_schema,
                route.responses,
                tuple(route.dependencies),
                route_node(route),
                route.openapi_extra,
                original,
                tuple(route.callbacks or ()),
            )


def websocket_routes(router: APIRouter) -> Iterator[tuple[str, Any]]:
    for path, route in iter_contract_routes(router.routes, include_mounts=False):
        if isinstance(getattr(route, "original_route", route), WebSocketRoute):
            yield path, route


def operation_contracts(catalog: ErrorCatalog) -> Callable[[Scope, AnyError], bool]:
    lookup = errors_by_identity(catalog)

    def declares(scope: Scope, error: AnyError) -> bool:
        if scope["type"] == "websocket":
            return handshake_declares(scope, error)
        route = matched_route(scope)
        if route is None:
            return False
        shared = inherited_contract(route)
        if error in shared.router_errors or error in shared.feature_errors:
            return True
        local = contracts_from_responses(
            scope["path"], getattr(route, "responses", {}), lookup
        )
        return error in local.errors

    return declares


def declared_endpoint(route: HttpRoute) -> Callable[..., object]:
    provenance = route_provenance(route.openapi_extra)
    if provenance is not None:
        return provenance.endpoint
    endpoint: Callable[..., object] = route.original_route.endpoint
    return endpoint


def describe_operation(
    declared_by: SourceRoute,
    route: HttpRoute,
    catalog: ErrorCatalog | None,
    *,
    lookup: Mapping[str, AnyError],
    application_dependencies: Sequence[RouteDependency],
    application_gate: Sequence[GateStep] = (),
) -> OperationInfo:
    name, router, source = declared_by
    if not takes_application_gate(source.original_route):
        application_gate = ()
    dependencies = _dependencies(
        route,
        source,
        router,
        application_dependencies=application_dependencies,
        application_gate=application_gate,
    )
    denied = gate_errors(application_gate)
    errors: list[ErrorInfo] = []
    declared, _, _ = contracts_from_responses(route.path, route.responses, lookup)
    inherited, _, feature_errors = inherited_contract(route)
    owned = inherited_contract(source).router_errors
    provenance = route_provenance(source.openapi_extra)
    error_origins = dict(provenance.error_origins) if provenance is not None else {}
    for error in dict.fromkeys((*inherited, *declared, *feature_errors)):
        if catalog is not None and not catalog.contains(error):
            raise undeclared_error(route.path)
        default = "route" if error in declared or error in inherited else "feature"
        origin = error_origins.get(str(id(error)), default)
        if origin == "route" and isinstance(router, HttpRouter):
            if error in router.gate_errors:
                origin = "router.requires"
            elif error in router.raises:
                origin = "router"
        if origin == "route" and error in denied:
            origin = "application.requires"
        if origin == "route" and any(error is item for item in inherited):
            origin = (
                "router.include_router"
                if any(error is item for item in owned)
                else "composition.router_factory"
            )
        errors.append(
            ErrorInfo(
                error.code,
                catalog.type_uri_for(error) if catalog is not None else error.type,
                error.status,
                origin,
                error.title,
            )
        )
    return OperationInfo(
        feature_name=name,
        operation_id=route.operation_id or route.unique_id,
        path=route.path,
        methods=tuple(sorted(route.methods)),
        dependencies=dependencies,
        errors=tuple(errors),
        include_in_schema=route.include_in_schema,
        gates=gate_names(route.dependencies),
        public=is_public(route.dependencies),
    )


def describe_socket(owner: str, path: str, route: Any) -> Iterator[OperationInfo]:
    endpoint = getattr(route, "endpoint", None)
    declared = attached_route(endpoint)
    names: tuple[str, ...] = getattr(declared, "operations", tuple)() or (route.name,)
    namespace = inherited_namespace(endpoint)
    own = getattr(declared, "operation_gates", {})
    errors = getattr(declared, "operation_errors", {})
    dependencies = getattr(route, "dependencies", ())
    features_by_operation = getattr(declared, "operation_owners", {})
    public: frozenset[str] = getattr(declared, "public_operations", frozenset())
    for name in names:
        gates = gate_names((*dependencies, *own.get(name, ())))
        yield OperationInfo(
            features_by_operation.get(name, owner),
            f"{namespace}.{name}" if namespace else name,
            path,
            ("WEBSOCKET",),
            gates=gates,
            errors=_websocket_errors(dependencies, errors.get(name, ())),
            public=not gates and (is_public(dependencies) or name in public),
        )


def _websocket_errors(
    dependencies: Sequence[RouteDependency], local: tuple[AnyError, ...]
) -> tuple[ErrorInfo, ...]:
    admitted: list[AnyError] = []
    for dependency in dependencies:
        if isinstance(dependency, AdmissionDependency):
            admitted.extend(dependency.errors)
    errors = dict.fromkeys((*admitted, *local))
    return tuple(
        ErrorInfo(e.code, e.type, e.status, "websocket", e.title) for e in errors
    )


def _dependencies(
    route: HttpRoute,
    source: HttpRoute,
    router: APIRouter,
    *,
    application_dependencies: Sequence[RouteDependency],
    application_gate: Sequence[GateStep],
) -> tuple[DependencyInfo, ...]:
    local = {id(dependency) for dependency in source.original_route.dependencies}
    provenance = route_provenance(source.openapi_extra)
    declared = dict(provenance.dependency_origins) if provenance is not None else {}
    origins = {
        id(dependency): "operation"
        if not declared and id(dependency) in local
        else "router.include_router"
        for dependency in source.dependencies
    }
    for dependency in router.dependencies:
        origins[id(dependency)] = "router"
    if isinstance(router, HttpRouter):
        for dependency in router.gate_dependencies:
            origins[id(dependency)] = "router.requires"
    origins.update(declared)
    for step in application_gate:
        origins[id(step.dependency)] = "application.requires"
    for application_dependency in application_dependencies:
        origins[id(application_dependency)] = "application"
    internal = (
        http_request_scope,
        *(
            dependency.dependency
            for dependency in route.dependencies
            if isinstance(dependency, AdmissionDependency)
        ),
    )
    pending = list(route.graph.children) if route.graph is not None else []
    result = [
        DependencyInfo(
            qualified_name(resolved.call),
            origins.get(id(dep), "composition.router_factory"),
        )
        for dep, resolved in zip(route.dependencies, pending, strict=False)
        if resolved.call not in internal and not is_public_marker(resolved.call)
    ]
    while pending:
        parameter_dependency = pending.pop(0)
        if (
            parameter_dependency.call in internal
            or is_public_marker(parameter_dependency.call)
            or injected_resolver_dependency(parameter_dependency.call) is not None
        ):
            continue
        name = qualified_name(parameter_dependency.call)
        if not any(item.name == name for item in result):
            result.append(DependencyInfo(name, "dependency"))
        pending.extend(parameter_dependency.children)
    return tuple(result)
