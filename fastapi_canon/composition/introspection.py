from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple, Self

from fastapi import APIRouter, FastAPI

from fastapi_canon.diagnostics import (
    CompositionInfo,
    FeatureInfo,
    McpEndpointInfo,
    McpOperationInfo,
    OperationInfo,
)
from fastapi_canon.diagnostics.models import extend_composition
from fastapi_canon.error.catalog import installed_catalog
from fastapi_canon.error.contracts import ErrorCatalog, errors_by_identity
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.routing import GateStep
from fastapi_canon.service import Service

from .operations import (
    APPLICATION,
    HttpRoute,
    SourceRoute,
    declared_endpoint,
    describe_operation,
    describe_socket,
    http_routes,
    websocket_routes,
)
from .sockets import describe_websockets, reject_long_close_reasons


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
    application_gate: Sequence[GateStep] = (),
) -> CompositionInfo:
    sources: list[SourceRoute] = []
    for name, contributions, *_ in features:
        for router in contributions:
            sources.extend(
                SourceRoute(name, router, route) for route in http_routes(router)
            )
    effective = list(http_routes(prepared_router))
    if len(sources) != len(effective):
        raise FeatureConfigurationError(
            "Prepared routers changed the number of HTTP operations"
        )
    lookup = errors_by_identity(catalog)
    operations = [
        describe_operation(
            SourceRoute(name, router, source),
            route,
            catalog,
            lookup=lookup,
            application_dependencies=application_router.dependencies,
            application_gate=application_gate,
        )
        for (name, router, source), route in zip(sources, effective, strict=True)
    ]
    reject_long_close_reasons(prepared_router.routes)
    sockets = (
        *_websocket_operations(features, prepared_router, shared_websocket),
        *websocket_operations,
    )
    return CompositionInfo(
        service=service,
        mcp_endpoints=mcp_endpoints,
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
        endpoints=tuple(map(declared_endpoint, effective)),
    )


def describe_application(app: FastAPI, description: CompositionInfo) -> CompositionInfo:
    catalog = installed_catalog(app)
    lookup = errors_by_identity(catalog)
    owned = {_OperationKey.of(operation) for operation in description.operations}
    routes: list[HttpRoute] = []
    operations: list[OperationInfo] = []
    for route in http_routes(app.router):
        operation = describe_operation(
            SourceRoute(APPLICATION, app.router, route),
            route,
            catalog,
            lookup=lookup,
            application_dependencies=app.router.dependencies,
        )
        if _OperationKey.of(operation) not in owned:
            routes.append(route)
            operations.append(operation)
    connected: set[str] = set()
    for feature in description.features:
        connected.update(op.path for op in feature.websocket_operations)
    sockets: list[OperationInfo] = []
    for path, socket in websocket_routes(app.router):
        if path not in connected:
            sockets.extend(describe_socket(APPLICATION, path, socket))
    return extend_composition(
        description,
        FeatureInfo(APPLICATION, tuple(operations), (), tuple(sockets)),
        endpoints=tuple(map(declared_endpoint, routes)),
        websockets=describe_websockets(app.routes),
    )


def operation_headers(
    router: APIRouter, known: tuple[OperationInfo, ...] = ()
) -> tuple[OperationInfo, ...]:
    owners = {_OperationKey.of(op): op.feature_name for op in known}
    result = []
    for route in http_routes(router):
        identity = route.operation_id or route.unique_id
        methods = tuple(sorted(route.methods))
        result.append(
            OperationInfo(
                owners.get(_OperationKey(identity, route.path, methods), APPLICATION),
                identity,
                route.path,
                methods,
                include_in_schema=route.include_in_schema,
            )
        )
    return tuple(result)


def _websocket_operations(
    features: Sequence[FeatureSource],
    prepared_router: APIRouter,
    shared_websocket: APIRouter | None,
) -> tuple[OperationInfo, ...]:
    owners: list[str] = []
    for name, contributions, *_ in features:
        for router in contributions:
            owners.extend(name for _ in websocket_routes(router))
    if shared_websocket is not None:
        owners.extend("" for _ in websocket_routes(shared_websocket))
    effective = list(websocket_routes(prepared_router))
    if len(owners) != len(effective):
        raise FeatureConfigurationError(
            "Prepared routers changed the number of WebSocket routes"
        )
    operations: list[OperationInfo] = []
    for owner, (path, route) in zip(owners, effective, strict=True):
        operations.extend(describe_socket(owner, path, route))
    return tuple(operations)


class _OperationKey(NamedTuple):
    operation_id: str | None
    path: str
    methods: tuple[str, ...]

    @classmethod
    def of(cls, operation: OperationInfo) -> Self:
        return cls(operation.operation_id, operation.path, operation.methods)
