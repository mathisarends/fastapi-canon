from __future__ import annotations

from functools import partial
from typing import Any, NamedTuple

from dishka import AsyncContainer
from fastapi import APIRouter, FastAPI

from fastapi_canon.integration import (
    CheckLog,
    Integration,
    IntegrationRoute,
    RouteContext,
    attached_route,
)
from fastapi_canon.traversal import iter_contract_routes

from .bindings import Availability, verified_types
from .configuration import CompositionConfig


def check_integration_routes(
    app: FastAPI,
    composition: CompositionConfig,
    routers: tuple[APIRouter, ...],
    *,
    container: AsyncContainer | None,
    external: bool,
    available: Availability,
    log: CheckLog,
) -> None:
    entries = _attached_entries(app, composition, routers)
    root = root_router(composition, routers)
    inherited = root.dependencies if root is not None else ()
    enabled: dict[object, Integration] = {
        type(item): item for item in composition.integrations.enabled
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
                available=partial(available, verified_types(dependencies)),
                dependencies=dependencies,
                integration=enabled.get(getattr(mounted, "integration", None)),
                log=log,
            )
        )


def root_router(
    composition: CompositionConfig, routers: tuple[APIRouter, ...] | None
) -> APIRouter | None:
    if composition.router_factory is None or not routers:
        return None
    return routers[0]


def verified_identities(
    composition: CompositionConfig,
    routers: tuple[APIRouter, ...],
    root: APIRouter | None,
) -> frozenset[type]:
    identities: set[type] = set()
    for feature in composition.all_features:
        for part in feature.integrations.parts:
            if isinstance(part, IntegrationRoute):
                identities.update(verified_types(getattr(part, "dependencies", ())))
    if root is not None:
        identities.update(verified_types(root.dependencies))
    for router in routers:
        for _, route in iter_contract_routes(router.routes, include_mounts=False):
            identities.update(verified_types(getattr(route, "dependencies", ())))
            integration = attached_route(getattr(route, "endpoint", None))
            identities.update(getattr(integration, "identities", ()))
    return frozenset(identities)


def _attached_entries(
    app: FastAPI, composition: CompositionConfig, routers: tuple[APIRouter, ...]
) -> list[_AttachedEntry]:
    entries = [
        _AttachedEntry("<application>", path, route)
        for path, route in iter_contract_routes(app.router.routes, include_mounts=False)
        if attached_route(getattr(route, "endpoint", None)) is not None
    ]
    owners: list[str] = []
    for feature in composition.all_features:
        for router in feature.all_routers:
            owners.extend(
                feature.name
                for _, route in iter_contract_routes(
                    router.routes, include_mounts=False
                )
                if attached_route(getattr(route, "endpoint", None)) is not None
            )
    if owners:
        wrapper = APIRouter(prefix=app.router.prefix)
        for router in routers:
            wrapper.include_router(router)
        effective = [
            (path, route)
            for path, route in iter_contract_routes(
                wrapper.routes, include_mounts=False
            )
            if attached_route(getattr(route, "endpoint", None)) is not None
        ]
        entries.extend(
            _AttachedEntry(owner, path, mounted)
            for owner, (path, mounted) in zip(owners, effective, strict=True)
        )
    for feature in composition.all_features:
        entries.extend(
            _AttachedEntry(feature.name, getattr(part, "path", ""), part)
            for part in feature.integrations.parts
            if isinstance(part, IntegrationRoute)
        )
    return entries


class _AttachedEntry(NamedTuple):
    owner: str
    path: str
    mounted: Any
