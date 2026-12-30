from dataclasses import replace
from functools import partial

from dishka import AsyncContainer
from fastapi import FastAPI
from starlette.types import Lifespan

from fastapi_canon.error.handlers import install_handlers
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import Installer

from .background import BackgroundPlan, BackgroundRun
from .checks import prepare_composition, raise_check_errors
from .configuration import (
    CompositionConfig,
    gate_results,
    logging_context,
)
from .credentials import bind_credentials
from .installation import (
    INSTALLATION_STATE_KEY,
    Installation,
    IntegrationFinalizers,
    include_feature_routes,
    integration_contract_routes,
    requested_installation,
)
from .lifespans import ApplicationLifespan, bind_lifespan, compose_lifespan
from .middleware import install_middleware, install_request_records
from .operations import operation_contracts
from .scopes import install_scopes
from .sockets import drain_lifespan, install_websocket_version, serves_websockets


def apply_composition(  # noqa: C901 -- installs each part in a fixed order
    app: FastAPI,
    composition: CompositionConfig,
    finalizers: IntegrationFinalizers,
    *,
    background: BackgroundRun,
) -> bool:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        msg = "app must be a FastAPI instance"
        raise FeatureConfigurationError(msg)
    requested = requested_installation(composition, finalizers, background)
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if installed is not None:
        if not isinstance(installed, Installation) or installed != requested:
            msg = "a different composition is already applied to this application"
            raise FeatureConfigurationError(msg)
        return False

    prepared = prepare_composition(app, composition, validate_jobs=background.validate)
    if prepared.missing_dependency is not None:
        raise prepared.missing_dependency
    raise_check_errors(prepared.report)
    if prepared.description is None:
        raise FeatureConfigurationError("Composition description is unavailable")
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

    bind_credentials(app, container, prepared.gate_types.references)
    install_websocket_version(app, composition.websocket)
    integrations = _CollectLifespans()
    integrations(app, container, prepared.installers, before_routes=True)
    original_lifespan = app.router.lifespan_context
    if container is not None:
        install_scopes(app, container)
    contract_routes = include_feature_routes(app, composition, installed_routers)
    for exception, handler in prepared.handlers:
        app.add_exception_handler(exception, handler)
    install_handlers(
        registry,
        app,
        declares=operation_contracts(registry),
        include_validation_errors=composition.errors.include_validation_errors,
        include_http_exceptions=composition.errors.include_http_exceptions,
        include_unhandled_errors=composition.errors.include_unhandled_errors,
    )
    integrations(app, container, prepared.installers, before_routes=False)
    if prepared.installers:
        contract_routes += integration_contract_routes(app, composition)
    middleware_startup = install_middleware(
        app, composition.middleware, outer=composition.outer_middleware
    )
    background_lifespans: tuple[ApplicationLifespan, ...] = ()
    plan = BackgroundPlan(background, exits_on_failure=composition.is_worker)
    if background.groups or background.leadership is not None:
        background_lifespans = (plan.lifespan(container),)
    socket_lifespans: tuple[ApplicationLifespan, ...] = ()
    if container is not None and serves_websockets((app.router,)):
        socket_lifespans = (drain_lifespan(container),)
    app.router.lifespan_context = compose_lifespan(
        original_lifespan,
        (
            *middleware_startup,
            *integrations.before_features,
            *lifespans,
            *integrations.after_features,
            *(router.lifespan_context for router in installed_routers),
            *background_lifespans,
            *socket_lifespans,
        ),
        logging=partial(logging_context, composition.logging, composition.service),
        close=partial(finalizers.close, container),
        finish=plan.finish,
    )

    install_request_records(app, composition)
    completed = replace(
        requested,
        container=container,
        description=prepared.description,
        contract_routes=contract_routes,
        report=prepared.report,
        gate_types=prepared.gate_types.supplied,
    )
    for result in gate_results(composition.overrides):
        app.dependency_overrides[result.step.check] = result
    setattr(app.state, INSTALLATION_STATE_KEY, completed)
    schema = prepared.schema
    app.openapi_schema = (
        dict(schema.document) if schema and schema.matches(app) else None
    )
    return True


class _CollectLifespans:
    def __init__(self) -> None:
        self.before_features: list[Lifespan[FastAPI]] = []
        self.after_features: list[Lifespan[FastAPI]] = []

    def __call__(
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
