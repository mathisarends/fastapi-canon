from __future__ import annotations

from collections.abc import Iterator
from inspect import unwrap
from itertools import chain
from typing import Any, get_type_hints

from dishka import DEFAULT_COMPONENT, DependencyKey, Scope
from fastapi import APIRouter, FastAPI
from fastapi.params import Depends

from fastapi_canon.integrations.base import CheckLog, McpIntegration
from fastapi_canon.routing import (
    admission_services,
    gate_steps,
    injected_dependency,
    injected_services,
    mcp_groups,
    route_provenance,
)
from fastapi_canon.routing.injected_route import endpoint_dependencies
from fastapi_canon.traversal import iter_contract_routes, route_node

from .bindings import Availability
from .checks import Preparation
from .configuration import (
    CompositionConfig,
    composition_routers,
    prepare_routers,
    referenced_settings,
)
from .environment import settings_keys
from .feature import feature_lifespans
from .integration_routes import check_integration_routes, gate_types, root_router
from .middleware import middleware_dependencies, middleware_references
from .scopes import reachable_keys
from .settings import find_integration


def standalone_settings(
    composition: CompositionConfig, prepared: Preparation
) -> tuple[DependencyKey, ...]:
    registered = _registered_settings(prepared)
    if composition.selected is None or not registered:
        return registered
    routers = prepare_routers(
        composition_routers(composition),
        composition.router_factory,
        lambda _prefix: None,
    )
    return required_settings(FastAPI(), composition, prepared, routers=routers)


def required_settings(
    app: FastAPI,
    composition: CompositionConfig,
    prepared: Preparation,
    *,
    routers: tuple[APIRouter, ...],
    jobs: tuple[Any, ...] = (),
) -> tuple[DependencyKey, ...]:
    container = prepared.container
    registered = _registered_settings(prepared)
    if composition.selected is None or container is None or not registered:
        return registered
    gates = gate_types(
        composition, (app.router, *routers), root_router(composition, routers)
    )
    services = chain(
        jobs,
        _startup_services(composition),
        _route_services(app, routers),
        _mcp_services(composition, routers),
        (
            field.model
            for field in (*gates.references, *referenced_settings(composition))
        ),
    )
    roots = chain(
        prepared.provided,
        (DependencyKey(service, DEFAULT_COMPONENT) for service in services),
        _endpoint_keys(app, routers),
        _integration_keys(app, composition, routers),
    )
    reachable = reachable_keys(container, roots)
    return tuple(key for key in registered if key in reachable)


def _registered_settings(prepared: Preparation) -> tuple[DependencyKey, ...]:
    container = prepared.container
    return () if container is None else tuple(settings_keys(container))


def _startup_services(composition: CompositionConfig) -> Iterator[Any]:
    hooks = feature_lifespans(composition.features)
    injected = (
        *(hook.injection.dependencies for hook in hooks),
        *map(middleware_dependencies, composition.middleware),
    )
    for _, service in chain.from_iterable(injected):
        yield service
    for declared in composition.middleware:
        for _, field in middleware_references(declared):
            yield field.model


def _route_services(app: FastAPI, routers: tuple[APIRouter, ...]) -> Iterator[Any]:
    shared = [item for item in app.router.dependencies if isinstance(item, Depends)]
    yield from admission_services(shared, path="/")
    for path, route in _routes(app, routers):
        yield from admission_services(getattr(route, "dependencies", ()), path=path)
        node = route_node(route)
        if node is not None:
            yield from injected_services(node)


def _mcp_services(
    composition: CompositionConfig, routers: tuple[APIRouter, ...]
) -> Iterator[Any]:
    if find_integration(composition.integrations, McpIntegration) is None:
        return
    gates: list[Depends] = []
    for group in mcp_groups(routers):
        for operation in group.operations:
            gates.extend(group.dependencies(operation))
            try:
                hints = get_type_hints(operation.function, include_extras=True)
            except NameError:
                continue
            for service in map(injected_dependency, hints.values()):
                if service is not None:
                    yield service
    for feature in composition.features:
        for part in feature.integrations:
            if issubclass(part.integration, McpIntegration):
                steps = gate_steps(getattr(part, "requires", ()))
                steps = steps or composition.default_steps
                gates.extend(step.dependency for step in steps)
    yield from admission_services(gates, path="/")


def _endpoint_keys(
    app: FastAPI, routers: tuple[APIRouter, ...]
) -> Iterator[DependencyKey]:
    for _, route in _routes(app, routers):
        provenance = route_provenance(getattr(route, "openapi_extra", None))
        endpoint = route.endpoint if provenance is None else provenance.endpoint
        for candidate in (endpoint, unwrap(endpoint)):
            try:
                yield from endpoint_dependencies(candidate)
            except Exception:  # noqa: BLE001 -- user endpoint wrappers may fail during inspection
                continue


def _integration_keys(
    app: FastAPI, composition: CompositionConfig, routers: tuple[APIRouter, ...]
) -> set[DependencyKey]:
    requested = _Requested()
    check_integration_routes(
        app,
        composition,
        routers,
        container=None,
        external=False,
        available=requested,
        log=CheckLog([], []),
    )
    return requested.keys


class _Requested(Availability):
    def __init__(self) -> None:
        super().__init__(None, frozenset())
        self.keys: set[DependencyKey] = set()

    def __call__(
        self,
        supplied: frozenset[type],  # noqa: ARG002 -- gate values reach no settings
        key: DependencyKey,
        through: Scope,  # noqa: ARG002 -- every scope can reach settings
    ) -> bool:
        self.keys.add(key)
        return True


def _routes(app: FastAPI, routers: tuple[APIRouter, ...]) -> Iterator[tuple[str, Any]]:
    for router in (app.router, *routers):
        yield from iter_contract_routes(router.routes, include_mounts=False)
