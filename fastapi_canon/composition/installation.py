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
from fastapi_canon.composition.lifespans import ApplicationLifespan, bind_lifespan
from fastapi_canon.composition.middleware import install_middleware
from fastapi_canon.composition.request_logging import install_request_logging
from fastapi_canon.composition.scopes import install_scopes
from fastapi_canon.diagnostics import (
    CompositionInfo,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import Installer
from fastapi_canon.openapi import (
    validate_openapi_contracts,
)
from fastapi_canon.routing.api_router import activate_child_policies
from fastapi_canon.routing.traversal import iter_contract_mounts, iter_contract_routes

if TYPE_CHECKING:
    from fastapi_canon.composition.configuration import CompositionConfig
    from fastapi_canon.composition.feature import ErrorOptions, Feature

INSTALLATION_STATE_KEY = "_fastapi_canon_installation"
type FeatureLifespan = Lifespan[FastAPI]


def installed_contract_routes(
    app: FastAPI,
) -> tuple[tuple[Feature, ...], tuple[ContractRoute, ...]]:
    """Return installed features and the routes each registered, across mounts.

    Each route records its feature, effective path and original route. Mounted
    FastAPI applications contribute their own compositions under the mount path.
    """
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    features = installed.features if isinstance(installed, Installation) else ()
    routes = installed.contract_routes if isinstance(installed, Installation) else ()
    for prefix, child in iter_contract_mounts(app.routes):
        if isinstance(child, FastAPI):
            child_features, child_routes = installed_contract_routes(child)
            features = (*features, *child_features)
            routes = (
                *routes,
                *(
                    ContractRoute(feature, prefix + path, route)
                    for feature, path, route in child_routes
                ),
            )
    return features, routes


class ContractRoute(NamedTuple):
    feature: Feature
    path: str
    route: object


@dataclass(frozen=True, slots=True)
class Installation:
    features: tuple[Feature, ...] = field(compare=False)
    feature_ids: tuple[int, ...]
    errors: ErrorOptions
    router_factory: Callable[[], APIRouter] | None = field(compare=False)
    router_factory_id: int | None
    integration_ids: tuple[int, ...]
    request_logging: bool
    override_ids: tuple[int, ...]
    middleware_ids: tuple[int, ...]
    outer_middleware_ids: tuple[int, ...]
    container: AsyncContainer | None = field(compare=False)
    finalizers: IntegrationFinalizers = field(compare=False)
    description: CompositionInfo | None = field(default=None, compare=False)
    contract_routes: tuple[ContractRoute, ...] = field(default=(), compare=False)


class IntegrationFinalizers:
    """Run integration finalizers at most once, last integration first."""

    def __init__(self, callbacks: tuple[Callable[[], None], ...]) -> None:
        self._callbacks = callbacks

    def __call__(self) -> None:
        callbacks, self._callbacks = self._callbacks, ()
        with ExitStack() as stack:
            for callback in callbacks:
                stack.callback(callback)

    async def close(self, container: AsyncContainer | None) -> None:
        try:
            if container is not None:
                await container.close()
        finally:
            self()


def pending_finalizers(
    app: object, composition: CompositionConfig
) -> IntegrationFinalizers:
    """Return the finalizers a first installation into *app* becomes responsible for."""
    if (
        not isinstance(app, FastAPI)
        or getattr(app.state, INSTALLATION_STATE_KEY, None) is not None
    ):
        return IntegrationFinalizers(())
    return IntegrationFinalizers(
        tuple(
            finalizer
            for integration in composition.integrations
            if (finalizer := integration.finalizer()) is not None
        )
    )


def apply_composition(
    app: FastAPI,
    composition: CompositionConfig,
    finalizers: IntegrationFinalizers,
) -> bool:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        msg = "app must be a FastAPI instance"
        raise FeatureConfigurationError(msg)
    requested = Installation(
        integration_ids=tuple(
            id(integration) for integration in composition.integrations
        ),
        request_logging=composition.request_logging,
        features=composition.features,
        feature_ids=tuple(id(feature) for feature in composition.features),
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
    handlers = flatten_handlers(composition.features)
    lifespans: tuple[ApplicationLifespan, ...] = tuple(
        bind_lifespan(feature.lifespan, feature_name=feature.name)
        for feature in composition.features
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
    for router in installed_routers:
        app.include_router(router)
    owners = tuple(
        feature
        for feature in composition.features
        for router in feature.routers
        for _ in iter_contract_routes(router.routes)
    )
    registered = tuple(iter_contract_routes(app.routes))[previous_routes:]
    contract_routes = tuple(
        ContractRoute(feature, path, getattr(route, "original_route", route))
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
    middleware_startup = install_middleware(
        app, composition.middleware, outer=composition.outer_middleware
    )
    app.router.lifespan_context = compose_lifespan(
        original_lifespan,
        (
            *middleware_startup,
            *integrations.before_features,
            *lifespans,
            *integrations.after_features,
            # include_router merged these into the app context after we captured
            # original_lifespan. Retain them inside the dependency lifetime.
            *router_lifespans(original_lifespan, installed_routers),
        ),
        container,
        finalizers=finalizers,
    )

    if composition.request_logging:
        install_request_logging(app)

    completed = replace(
        requested,
        container=container,
        description=prepared.description,
        contract_routes=contract_routes,
    )
    for router in installed_routers:
        activate_child_policies(router)
    setattr(app.state, INSTALLATION_STATE_KEY, completed)
    return True


def installed_description(app: FastAPI) -> CompositionInfo:
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if not isinstance(installed, Installation) or installed.description is None:
        raise FeatureConfigurationError(
            "Apply a Composition before inspecting the application"
        )
    return installed.description


async def close_installed_app(app: FastAPI) -> None:
    """Release the installation of a disposable app whose lifespan never ran."""
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if isinstance(installed, Installation):
        await installed.finalizers.close(installed.container)


def validate_applied_composition(app: object, composition: CompositionConfig) -> None:
    if not isinstance(app, FastAPI):
        msg = "app must be a FastAPI instance"
        raise FeatureConfigurationError(msg)
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    expected_router_factory_id = (
        id(composition.router_factory)
        if composition.router_factory is not None
        else None
    )
    if not isinstance(installed, Installation) or (
        installed.integration_ids
        != tuple(id(integration) for integration in composition.integrations)
        or installed.feature_ids
        != tuple(id(feature) for feature in composition.features)
        or installed.errors != composition.errors
        or installed.request_logging != composition.request_logging
        or installed.override_ids
        != tuple(id(source) for source in composition.overrides)
        or installed.middleware_ids
        != tuple(id(entry) for entry in composition.middleware)
        or installed.outer_middleware_ids
        != tuple(id(entry) for entry in composition.outer_middleware)
        or installed.router_factory_id != expected_router_factory_id
    ):
        msg = "composition must be applied to the application before validation"
        raise FeatureConfigurationError(msg)


def router_lifespans(
    original: FeatureLifespan, routers: tuple[APIRouter, ...]
) -> tuple[FeatureLifespan, ...]:
    """Return router lifespans that the composed app lifespan must run.

    A router without ``lifespan=`` gets a default lifespan that runs its
    ``on_startup``/``on_shutdown`` handlers. ``include_router`` also copies those
    handlers to the app, whose own default lifespan runs them. Keep the router's
    default lifespan only when the app's lifespan does not, so each handler runs
    exactly once.
    """
    default = type(APIRouter().lifespan_context)
    app_runs_handlers = isinstance(original, default)
    return tuple(
        router.lifespan_context
        for router in routers
        if not (app_runs_handlers and isinstance(router.lifespan_context, default))
    )


def compose_lifespan(
    original: FeatureLifespan,
    feature_lifespans: tuple[ApplicationLifespan, ...],
    container: AsyncContainer | None,
    *,
    finalizers: IntegrationFinalizers,
) -> FeatureLifespan:
    @asynccontextmanager
    async def composed(app: FastAPI) -> AsyncGenerator[Mapping[str, Any], None]:
        async with AsyncExitStack() as stack:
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


class _IntegrationLifespans:
    """Collects integration lifespans, grouped around the feature lifespans."""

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
