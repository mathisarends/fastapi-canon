from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple

from fastapi import APIRouter
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from starlette.routing import WebSocketRoute

from fastapi_canon.diagnostics import (
    CompositionInfo,
    DependencyInfo,
    ErrorInfo,
    FeatureInfo,
    McpEndpointInfo,
    McpOperationInfo,
    OperationInfo,
    qualified_name,
)
from fastapi_canon.error import AnyError
from fastapi_canon.error.contracts import (
    ErrorCatalog,
    contracts_from_responses,
    errors_by_identity,
)
from fastapi_canon.error.openapi import inherited_contract
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import attached_route
from fastapi_canon.routing import (
    AdmissionDependency,
    HttpRouter,
    RouteDependency,
    gate_names,
    injected_resolver_dependency,
    route_provenance,
)
from fastapi_canon.service import Service
from fastapi_canon.traversal import iter_contract_routes

from .sockets import describe_websockets


class FeatureSource(NamedTuple):
    name: str
    routers: tuple[APIRouter, ...]
    providers: tuple[str, ...]
    uninstrumented_ports: tuple[str, ...] | None = None


def describe_composition(
    features: Sequence[FeatureSource],
    prepared_router: APIRouter,
    catalog: ErrorCatalog | None,
    *,
    application_router: APIRouter,
    service: Service | None = None,
    mcp_endpoints: tuple[McpEndpointInfo, ...] = (),
    mcp_operations: tuple[McpOperationInfo, ...] = (),
    websocket_operations: tuple[OperationInfo, ...] = (),
    shared_websocket: APIRouter | None = None,
) -> CompositionInfo:
    sources: list[_SourceRoute] = []
    for name, contributions, *_ in features:
        for router in contributions:
            sources.extend(
                _SourceRoute(name, router, route) for route in http_routes(router)
            )
    effective = list(http_routes(prepared_router))
    if len(sources) != len(effective):
        raise FeatureConfigurationError(
            "Prepared routers changed the number of HTTP operations"
        )
    operations: list[OperationInfo] = []
    lookup = errors_by_identity(catalog)
    for (name, router, source), route in zip(sources, effective, strict=True):
        dependencies = _dependencies(
            route,
            source,
            router,
            application_dependencies=application_router.dependencies,
        )
        errors: list[ErrorInfo] = []
        declared, _, _ = contracts_from_responses(route.path, route.responses, lookup)
        inherited, _, feature_errors = inherited_contract(route)
        owned = inherited_contract(source).router_errors
        provenance = route_provenance(source.openapi_extra)
        error_origins = dict(provenance.error_origins) if provenance is not None else {}
        for error in dict.fromkeys((*inherited, *declared, *feature_errors)):
            default = "route" if error in declared or error in inherited else "feature"
            origin = error_origins.get(str(id(error)), default)
            if origin == "route" and isinstance(router, HttpRouter):
                if error in router.gate_errors:
                    origin = "router.requires"
                elif error in router.raises:
                    origin = "router"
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
        operations.append(
            OperationInfo(
                feature_name=name,
                operation_id=route.operation_id or route.unique_id,
                path=route.path,
                methods=tuple(sorted(route.methods)),
                dependencies=dependencies,
                errors=tuple(errors),
                include_in_schema=route.include_in_schema,
                gates=gate_names(route.dependencies),
            )
        )
    sockets = (
        *_websocket_operations(features, prepared_router, shared_websocket),
        *websocket_operations,
    )
    return CompositionInfo(
        service=service,
        mcp_endpoints=mcp_endpoints,
        websockets=describe_websockets(prepared_router.routes),
        features=tuple(
            FeatureInfo(
                name,
                tuple(op for op in operations if op.feature_name == name),
                providers,
                tuple(op for op in sockets if op.feature_name == name),
                uninstrumented_ports,
                tuple(op for op in mcp_operations if op.feature_name == name),
            )
            for name, _, providers, uninstrumented_ports in features
        ),
        operations=tuple(operations),
        endpoints=tuple(
            provenance.endpoint
            if (provenance := route_provenance(route.openapi_extra)) is not None
            else route.original_route.endpoint
            for route in effective
        ),
    )


def operation_headers(
    router: APIRouter, known: tuple[OperationInfo, ...] = ()
) -> tuple[OperationInfo, ...]:
    owners = {(op.operation_id, op.path, op.methods): op.feature_name for op in known}
    result = []
    for route in http_routes(router):
        identity = route.operation_id or route.unique_id
        methods = tuple(sorted(route.methods))
        result.append(
            OperationInfo(
                owners.get((identity, route.path, methods), "<application>"),
                identity,
                route.path,
                methods,
                include_in_schema=route.include_in_schema,
            )
        )
    return tuple(result)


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
                route.dependant,
                route.openapi_extra,
                original,
                tuple(route.callbacks or ()),
            )


@dataclass(frozen=True, slots=True)
class HttpRoute:
    path: str
    operation_id: str | None
    unique_id: str
    methods: tuple[str, ...]
    include_in_schema: bool
    # smelt: ignore-next[typing/untyped-dict-field] -- FastAPI route responses
    responses: Mapping[str, Any]
    dependencies: tuple[RouteDependency, ...]
    dependant: Dependant | None
    # smelt: ignore-next[typing/untyped-dict-field] -- FastAPI route openapi_extra
    openapi_extra: Mapping[str, Any] | None
    original_route: APIRoute
    callbacks: tuple[object, ...] = ()


def _websocket_operations(
    features: Sequence[FeatureSource],
    prepared_router: APIRouter,
    shared_websocket: APIRouter | None,
) -> tuple[OperationInfo, ...]:
    owners: list[str] = []
    for name, contributions, *_ in features:
        for router in contributions:
            owners.extend(name for _ in _websocket_routes(router))
    if shared_websocket is not None:
        owners.extend("" for _ in _websocket_routes(shared_websocket))
    effective = list(_websocket_routes(prepared_router))
    if len(owners) != len(effective):
        raise FeatureConfigurationError(
            "Prepared routers changed the number of WebSocket routes"
        )
    operations: list[OperationInfo] = []
    for owner, (path, route) in zip(owners, effective, strict=True):
        declared = attached_route(getattr(route, "endpoint", None))
        names: tuple[str, ...] = getattr(declared, "operations", tuple)() or (
            route.name,
        )
        own = getattr(declared, "operation_gates", {})
        errors = getattr(declared, "operation_errors", {})
        dependencies = getattr(route, "dependencies", ())
        features_by_operation = getattr(declared, "operation_owners", {})
        operations.extend(
            OperationInfo(
                features_by_operation.get(name, owner),
                name,
                path,
                ("WEBSOCKET",),
                gates=gate_names((*dependencies, *own.get(name, ()))),
                errors=_websocket_errors(dependencies, errors.get(name, ())),
            )
            for name in names
        )
    return tuple(operations)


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


def _websocket_routes(router: APIRouter) -> Iterator[tuple[str, Any]]:
    for path, route in iter_contract_routes(router.routes, include_mounts=False):
        if isinstance(getattr(route, "original_route", route), WebSocketRoute):
            yield path, route


class _SourceRoute(NamedTuple):
    feature: str
    router: APIRouter
    route: HttpRoute


def _dependencies(
    route: HttpRoute,
    source: HttpRoute,
    router: APIRouter,
    *,
    application_dependencies: Sequence[RouteDependency],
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
    for application_dependency in application_dependencies:
        origins[id(application_dependency)] = "application"
    admission = tuple(
        dependency.dependency
        for dependency in route.dependencies
        if isinstance(dependency, AdmissionDependency)
    )
    pending = list(route.dependant.dependencies) if route.dependant is not None else []
    result = [
        DependencyInfo(
            qualified_name(resolved.call),
            origins.get(id(dep), "composition.router_factory"),
        )
        for dep, resolved in zip(route.dependencies, pending, strict=False)
        if not isinstance(dep, AdmissionDependency)
    ]
    while pending:
        parameter_dependency = pending.pop(0)
        if (
            parameter_dependency.call in admission
            or injected_resolver_dependency(parameter_dependency.call) is not None
        ):
            continue
        name = qualified_name(parameter_dependency.call)
        if not any(item.name == name for item in result):
            result.append(DependencyInfo(name, "dependency"))
        pending.extend(parameter_dependency.dependencies)
    return tuple(result)
