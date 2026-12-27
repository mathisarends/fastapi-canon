from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from dishka import AsyncContainer
from fastapi import APIRouter, FastAPI

from fastapi_canon.diagnostics import CheckReport, CompositionInfo
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import Integration, attached_route
from fastapi_canon.traversal import iter_contract_mounts, iter_contract_routes

from .configuration import CompositionConfig, owned_routers

if TYPE_CHECKING:
    from fastapi_canon.service import Service

    from .background import BackgroundRun
    from .bundle import Bundle
    from .feature import ErrorOptions, Feature
    from .inputs import Logging

INSTALLATION_STATE_KEY = "_fastapi_canon_installation"


class InstalledContracts(NamedTuple):
    features: tuple[Feature, ...]
    bundles: tuple[Bundle, ...]
    routes: tuple[ContractRoute, ...]


def installed_contract_routes(app: FastAPI) -> InstalledContracts:
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    features = installed.features if isinstance(installed, Installation) else ()
    bundles = installed.bundles if isinstance(installed, Installation) else ()
    routes = installed.contract_routes if isinstance(installed, Installation) else ()
    for prefix, child in iter_contract_mounts(app.routes):
        if isinstance(child, FastAPI):
            mounted = installed_contract_routes(child)
            features = (*features, *mounted.features)
            bundles = (*bundles, *mounted.bundles)
            routes = (
                *routes,
                *(entry._replace(path=prefix + entry.path) for entry in mounted.routes),
            )
    return InstalledContracts(features, bundles, routes)


class ContractRoute(NamedTuple):
    feature: Feature
    path: str
    route: object
    bundle: Bundle | None


@dataclass(frozen=True, slots=True)
class Installation:
    bundles: tuple[Bundle, ...]
    features: tuple[Feature, ...] = field(compare=False)
    feature_ids: tuple[int, ...]
    errors: ErrorOptions
    router_factory: Callable[[], APIRouter] | None = field(compare=False)
    router_factory_id: int | None
    integration_ids: tuple[int, ...]
    service: Service | None
    logging: Logging | None
    request_logging: bool
    background: BackgroundRun
    worker: bool
    override_ids: tuple[int, ...]
    middleware_ids: tuple[int, ...]
    outer_middleware_ids: tuple[int, ...]
    container: AsyncContainer | None = field(compare=False)
    finalizers: IntegrationFinalizers = field(compare=False)
    description: CompositionInfo | None = field(default=None, compare=False)
    contract_routes: tuple[ContractRoute, ...] = field(default=(), compare=False)
    report: CheckReport | None = field(default=None, compare=False)
    gate_types: frozenset[type] = field(default=frozenset(), compare=False)
    integrations: tuple[Integration, ...] = field(default=(), compare=False)
    composition: CompositionConfig | None = field(default=None, compare=False)


class IntegrationFinalizers:
    def __init__(self, stack: ExitStack) -> None:
        self._stack = stack

    def __call__(self) -> None:
        self._stack.close()

    async def close(self, container: AsyncContainer | None) -> None:
        try:
            if container is not None:
                await container.close()
        finally:
            self()


def pending_finalizers(
    app: object, composition: CompositionConfig
) -> IntegrationFinalizers:
    if (
        not isinstance(app, FastAPI)
        or getattr(app.state, INSTALLATION_STATE_KEY, None) is not None
    ):
        return IntegrationFinalizers(ExitStack())
    return integration_finalizers(composition)


def integration_finalizers(composition: CompositionConfig) -> IntegrationFinalizers:
    with ExitStack() as stack:
        for integration in composition.all_integrations:
            finalizer = integration.finalizer()
            if finalizer is not None:
                stack.callback(finalizer)
        return IntegrationFinalizers(stack.pop_all())


def installed_description(app: FastAPI) -> CompositionInfo:
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if not isinstance(installed, Installation) or installed.description is None:
        raise FeatureConfigurationError(
            "Apply a Composition before inspecting the application"
        )
    return installed.description


async def close_installed_app(app: FastAPI) -> None:
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if isinstance(installed, Installation):
        await installed.finalizers.close(installed.container)


def validate_applied_composition(app: object, composition: CompositionConfig) -> None:
    if not isinstance(app, FastAPI):
        msg = "app must be a FastAPI instance"
        raise FeatureConfigurationError(msg)
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if not isinstance(installed, Installation) or installed != requested_installation(
        composition, installed.finalizers, installed.background
    ):
        msg = "composition must be applied to the application before validation"
        raise FeatureConfigurationError(msg)


def include_feature_routes(
    app: FastAPI, composition: CompositionConfig, routers: tuple[APIRouter, ...]
) -> tuple[ContractRoute, ...]:
    previous_routes = len(tuple(iter_contract_routes(app.routes)))
    _include_routes_without_event_handlers(app, routers)
    owners: list[Feature] = []
    for feature, router in owned_routers(composition):
        owners.extend(feature for _ in iter_contract_routes(router.routes))
    registered = tuple(iter_contract_routes(app.routes))[previous_routes:]
    bundles = _bundles_by_feature(composition)
    routes = [
        ContractRoute(
            feature,
            path,
            getattr(route, "original_route", route),
            bundles.get(feature.name),
        )
        for feature, (path, route) in zip(owners, registered, strict=True)
    ]
    shared = composition.shared_websocket
    if shared is not None:
        mounted = len(tuple(iter_contract_routes(shared.router.routes)))
        shared_routes = routes[-mounted:]
        contributors = shared.features[1:]
        for feature in composition.all_features:
            if feature.name in contributors:
                bundle = bundles.get(feature.name)
                routes.extend(
                    entry._replace(feature=feature, bundle=bundle)
                    for entry in shared_routes
                )
    return tuple(routes)


def integration_contract_routes(
    app: FastAPI, composition: CompositionConfig
) -> tuple[ContractRoute, ...]:
    owners = {feature.name: feature for feature in composition.all_features}
    bundles = _bundles_by_feature(composition)
    routes: list[ContractRoute] = []
    for path, route in iter_contract_routes(app.routes, include_mounts=False):
        declaration = attached_route(getattr(route, "endpoint", None))
        if declaration is None or declaration.owner_feature is None:
            continue
        feature = owners[declaration.owner_feature]
        original = getattr(route, "original_route", route)
        routes.append(ContractRoute(feature, path, original, bundles.get(feature.name)))
    return tuple(routes)


def requested_installation(
    composition: CompositionConfig,
    finalizers: IntegrationFinalizers,
    background: BackgroundRun,
) -> Installation:
    router_factory = composition.router_factory
    router_factory_id = id(router_factory) if router_factory is not None else None
    return Installation(
        background=background,
        worker=composition.is_worker,
        integration_ids=tuple(
            id(integration) for integration in composition.all_integrations
        ),
        integrations=composition.all_integrations,
        service=composition.service,
        logging=composition.logging,
        request_logging=composition.request_logging,
        bundles=composition.bundles,
        features=composition.all_features,
        feature_ids=tuple(id(feature) for feature in composition.all_features),
        errors=composition.errors,
        router_factory=router_factory,
        router_factory_id=router_factory_id,
        override_ids=tuple(id(source) for source in composition.overrides),
        middleware_ids=tuple(id(entry) for entry in composition.middleware),
        outer_middleware_ids=tuple(id(entry) for entry in composition.outer_middleware),
        container=None,
        finalizers=finalizers,
        composition=composition,
    )


def _bundles_by_feature(composition: CompositionConfig) -> dict[str, Bundle]:
    bundles: dict[str, Bundle] = {}
    for bundle in composition.bundles:
        bundles.update((feature.name, bundle) for feature in bundle.features)
    return bundles


def _include_routes_without_event_handlers(
    app: FastAPI, routers: tuple[APIRouter, ...]
) -> None:
    startup = len(app.router.on_startup)
    shutdown = len(app.router.on_shutdown)
    for router in routers:
        app.include_router(router)
    del app.router.on_startup[startup:]
    del app.router.on_shutdown[shutdown:]
