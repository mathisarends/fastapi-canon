from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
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
from .gate_security import install_gate_security
from .installation import (
    INSTALLATION_STATE_KEY,
    Installation,
    include_feature_routes,
    integration_contract_routes,
    requested_installation,
)
from .lifespans import FeatureLifespan
from .middleware import install_middleware, install_request_records
from .operations import operation_contracts
from .process import IntegrationFinalizers, LifespanState, Process, Stage
from .scopes import install_scopes
from .sockets import drained_sockets, install_websocket_version, serves_websockets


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
        raise FeatureConfigurationError("Application description is unavailable")
    lifespans = tuple(
        FeatureLifespan.declared(feature.name, feature.lifespan)
        for feature in composition.features
        if feature.lifespan is not None
    )
    installed_routers = prepared.routers
    registry = prepared.registry
    if registry is None:
        raise FeatureConfigurationError("Composed error catalog is unavailable")
    container = prepared.container

    credential_names = bind_credentials(app, container, prepared.gate_types.references)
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
    app.router.lifespan_context = _ApplicationLifespan(
        process=Process(
            container,
            finalizers,
            partial(logging_context, composition.logging, composition.service),
        ),
        before_features=(
            original_lifespan,
            *middleware_startup,
            *integrations.before_features,
        ),
        features=lifespans,
        after_features=(
            *integrations.after_features,
            *(router.lifespan_context for router in installed_routers),
        ),
        plan=BackgroundPlan(background, exits_on_failure=composition.is_worker),
        runs_jobs=bool(background.groups),
        drains_sockets=serves_websockets((app.router,)),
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
    install_gate_security(app, credential_names)
    setattr(app.state, INSTALLATION_STATE_KEY, completed)
    schema = prepared.schema
    app.openapi_schema = (
        dict(schema.document) if schema and schema.matches(app) else None
    )
    return True


@dataclass(frozen=True, slots=True, kw_only=True)
class _ApplicationLifespan:
    process: Process
    before_features: tuple[Lifespan[FastAPI], ...]
    features: tuple[FeatureLifespan, ...]
    after_features: tuple[Lifespan[FastAPI], ...]
    plan: BackgroundPlan
    runs_jobs: bool
    drains_sockets: bool

    @asynccontextmanager
    async def __call__(self, app: FastAPI) -> AsyncGenerator[LifespanState]:
        try:
            async with self.process.open(self._stages(app)) as state:
                yield state
        finally:
            self.plan.finish()

    def _stages(self, app: FastAPI) -> Iterator[Stage]:
        app.openapi()
        for lifespan in self.before_features:
            yield partial(lifespan, app)
        for feature in self.features:
            container = getattr(app.state, "dishka_container", None)
            yield partial(feature.open, container, app)
        for lifespan in self.after_features:
            yield partial(lifespan, app)
        container = self.process.container
        if self.runs_jobs:
            yield partial(self.plan.open, container)
        if self.drains_sockets and container is not None:
            yield partial(drained_sockets, container)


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
