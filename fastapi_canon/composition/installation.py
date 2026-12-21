from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, NamedTuple

from dishka import (
    AsyncContainer,
)
from fastapi import APIRouter, FastAPI
from starlette.types import Lifespan

from fastapi_canon.composition.checks import (
    flatten_handlers,
    prepare_composition,
    raise_check_errors,
)
from fastapi_canon.composition.configuration import (
    CompositionConfig,
    background_plan,
    logging_context,
)
from fastapi_canon.composition.lifespans import ApplicationLifespan, bind_lifespan
from fastapi_canon.composition.middleware import install_middleware
from fastapi_canon.composition.scopes import install_scopes
from fastapi_canon.diagnostics import (
    CompositionInfo,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import Installer, attached_route
from fastapi_canon.openapi import (
    validate_openapi_contracts,
)
from fastapi_canon.routing.traversal import iter_contract_mounts, iter_contract_routes

if TYPE_CHECKING:
    from fastapi_canon.composition.background import BackgroundOptions
    from fastapi_canon.composition.bundle import Bundle
    from fastapi_canon.composition.feature import ErrorOptions, Feature
    from fastapi_canon.logging import Logging
    from fastapi_canon.service import Service

INSTALLATION_STATE_KEY = "_fastapi_canon_installation"
type FeatureLifespan = Lifespan[FastAPI]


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
    background: BackgroundOptions | None
    override_ids: tuple[int, ...]
    middleware_ids: tuple[int, ...]
    outer_middleware_ids: tuple[int, ...]
    container: AsyncContainer | None = field(compare=False)
    finalizers: IntegrationFinalizers = field(compare=False)
    description: CompositionInfo | None = field(default=None, compare=False)
    contract_routes: tuple[ContractRoute, ...] = field(default=(), compare=False)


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
    with ExitStack() as stack:
        for integration in composition.integrations.enabled:
            finalizer = integration.finalizer()
            if finalizer is not None:
                stack.callback(finalizer)
        return IntegrationFinalizers(stack.pop_all())


def apply_composition(
    app: FastAPI,
    composition: CompositionConfig,
    finalizers: IntegrationFinalizers,
    *,
    background: BackgroundOptions | None,
) -> bool:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        msg = "app must be a FastAPI instance"
        raise FeatureConfigurationError(msg)
    requested = _requested_installation(composition, finalizers, background)
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if installed is not None:
        if not isinstance(installed, Installation) or installed != requested:
            msg = "a different composition is already applied to this application"
            raise FeatureConfigurationError(msg)
        return False

    prepared = prepare_composition(app, composition)
    if prepared.missing_dependency is not None:
        raise prepared.missing_dependency
    raise_check_errors(prepared.report)
    if prepared.description is None:
        raise FeatureConfigurationError("Composition description is unavailable")
    handlers = flatten_handlers(composition.all_features)
    lifespans: tuple[ApplicationLifespan, ...] = tuple(
        bind_lifespan(feature.lifespan, feature_name=feature.name)
        for feature in composition.all_features
        if feature.lifespan is not None
    )
    installed_routers = prepared.routers
    registry = prepared.registry
    if registry is None:
        raise FeatureConfigurationError("Composed error catalog is unavailable")
    container = prepared.container

    integrations = _IntegrationLifespans()
    integrations.install(app, container, prepared.installers, before_routes=True)
    original_lifespan = app.router.lifespan_context
    if container is not None:
        install_scopes(app, container)
    previous_routes = len(tuple(iter_contract_routes(app.routes)))
    _include_routes_without_event_handlers(app, installed_routers)
    feature_routers = [
        (feature, router)
        for feature in composition.all_features
        for router in feature.all_routers
    ]
    owners = tuple(
        feature
        for feature, router in feature_routers
        for _ in iter_contract_routes(router.routes)
    )
    registered = tuple(iter_contract_routes(app.routes))[previous_routes:]
    bundles = {
        feature.name: bundle
        for bundle in composition.bundles
        for feature in bundle.features
    }
    contract_routes = tuple(
        ContractRoute(
            feature,
            path,
            getattr(route, "original_route", route),
            bundles.get(feature.name),
        )
        for feature, (path, route) in zip(owners, registered, strict=True)
    )
    for exception, handler in handlers:
        app.add_exception_handler(exception, handler)
    registry.install(
        app,
        include_validation_error=composition.errors.include_validation_error,
        include_http_exceptions=composition.errors.include_http_exceptions,
        include_unhandled_error=composition.errors.include_unhandled_error,
    )
    integrations.install(app, container, prepared.installers, before_routes=False)
    if prepared.installers:
        contract_routes += _integration_contracts(
            app, composition.all_features, bundles
        )
    middleware_startup = install_middleware(
        app, composition.middleware, outer=composition.outer_middleware
    )
    background_lifespans: tuple[ApplicationLifespan, ...] = ()
    if background is not None and any(
        feature.background for feature in composition.all_features
    ):
        plan = background_plan(composition)
        background_lifespans = (plan.lifespan(container, background),)
    app.router.lifespan_context = compose_lifespan(
        original_lifespan,
        (
            *middleware_startup,
            *integrations.before_features,
            *lifespans,
            *integrations.after_features,
            *(router.lifespan_context for router in installed_routers),
            *background_lifespans,
        ),
        container,
        service=composition.service,
        logging=composition.logging,
        finalizers=finalizers,
    )

    if composition.logging is not None or composition.request_logging:
        from fastapi_canon.composition.request_logging import install_request_logging

        requests = composition.logging.requests if composition.logging else None
        install_request_logging(app, requests)

    completed = replace(
        requested,
        container=container,
        description=prepared.description,
        contract_routes=contract_routes,
    )
    setattr(app.state, INSTALLATION_STATE_KEY, completed)
    schema = prepared.schema
    app.openapi_schema = (
        dict(schema.document) if schema and schema.matches(app) else None
    )
    return True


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
    if not isinstance(installed, Installation) or installed != _requested_installation(
        composition, installed.finalizers, installed.background
    ):
        msg = "composition must be applied to the application before validation"
        raise FeatureConfigurationError(msg)


def compose_lifespan(
    original: FeatureLifespan,
    feature_lifespans: tuple[ApplicationLifespan, ...],
    container: AsyncContainer | None,
    *,
    service: Service | None,
    logging: Logging | None,
    finalizers: IntegrationFinalizers,
) -> FeatureLifespan:
    @asynccontextmanager
    # smelt: ignore-next[typing/untyped-dict-return] -- Starlette lifespan state
    async def composed(app: FastAPI) -> AsyncGenerator[Mapping[str, Any], None]:
        async with AsyncExitStack() as stack:
            try:
                stack.enter_context(logging_context(logging, service))
            finally:
                stack.push_async_callback(finalizers.close, container)
            validate_openapi_contracts(app)
            states: list[Mapping[str, object]] = []
            original_state = await stack.enter_async_context(original(app))
            if original_state is not None:
                states.append(original_state)
            for lifespan in feature_lifespans:
                state = await stack.enter_async_context(lifespan(app))
                if state is not None:
                    states.append(state)
            merged_state = {
                key: value for state in states for key, value in state.items()
            }
            yield merged_state

    return composed


def _integration_contracts(
    app: FastAPI, features: tuple[Feature, ...], bundles: dict[str, Bundle]
) -> tuple[ContractRoute, ...]:
    owners = {feature.name: feature for feature in features}
    routes = []
    for path, route in iter_contract_routes(app.routes, include_mounts=False):
        declaration = attached_route(getattr(route, "endpoint", None))
        if declaration is None or declaration.owner_feature is None:
            continue
        feature = owners[declaration.owner_feature]
        original = getattr(route, "original_route", route)
        routes.append(ContractRoute(feature, path, original, bundles.get(feature.name)))
    return tuple(routes)


def _include_routes_without_event_handlers(
    app: FastAPI, routers: tuple[APIRouter, ...]
) -> None:
    startup = len(app.router.on_startup)
    shutdown = len(app.router.on_shutdown)
    for router in routers:
        app.include_router(router)
    del app.router.on_startup[startup:]
    del app.router.on_shutdown[shutdown:]


def _requested_installation(
    composition: CompositionConfig,
    finalizers: IntegrationFinalizers,
    background: BackgroundOptions | None,
) -> Installation:
    return Installation(
        background=background,
        integration_ids=tuple(
            id(integration) for integration in composition.integrations.enabled
        ),
        service=composition.service,
        logging=composition.logging,
        request_logging=composition.request_logging,
        bundles=composition.bundles,
        features=composition.all_features,
        feature_ids=tuple(id(feature) for feature in composition.all_features),
        errors=composition.errors,
        router_factory=composition.router_factory,
        router_factory_id=(
            id(composition.router_factory)
            if composition.router_factory is not None
            else None
        ),
        override_ids=tuple(id(source) for source in composition.overrides),
        middleware_ids=tuple(id(entry) for entry in composition.middleware),
        outer_middleware_ids=tuple(id(entry) for entry in composition.outer_middleware),
        container=None,
        finalizers=finalizers,
    )


class _IntegrationLifespans:
    def __init__(self) -> None:
        self.before_features: list[FeatureLifespan] = []
        self.after_features: list[FeatureLifespan] = []

    def install(
        self,
        app: FastAPI,
        container: AsyncContainer | None,
        installers: tuple[Installer, ...],
        *,
        before_routes: bool,
    ) -> None:
        for installer in installers:
            if installer.before_routes is not before_routes:
                continue
            lifespan = installer.install(app, container)
            if lifespan is None:
                continue
            if installer.before_features:
                self.before_features.append(lifespan)
            else:
                self.after_features.append(lifespan)
