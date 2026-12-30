from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from functools import partial

from dishka import DEFAULT_COMPONENT, AsyncContainer, DependencyKey, Scope

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import (
    DatabaseIntegration,
    Integration,
    TelemetryIntegration,
)

from .background import BackgroundPlan, BackgroundRun
from .configuration import CompositionConfig, background_run
from .lifespans import FeatureLifespan, read_signature
from .log_references import check_references
from .process import Stage
from .runtime import standalone_container
from .scopes import background_dependency_available


class StandaloneWorker:
    def __init__(self, composition: CompositionConfig) -> None:
        _check_declarations(composition)
        if composition.logging is not None:
            check_references(composition)
        self._composition = composition
        self._plan = BackgroundPlan(_work(composition), exits_on_failure=True)
        self.name = composition.service.name if composition.service else "worker"

    @property
    def failed(self) -> bool:
        return self._plan.failed

    @asynccontextmanager
    async def open(self) -> AsyncGenerator[None]:
        async with standalone_container(self._composition, self._stages):
            yield

    def _stages(self, container: AsyncContainer) -> Iterator[Stage]:
        self._plan.validate(container)
        lifespans = tuple(_lifespans(self._composition, container))
        telemetry = self._composition.telemetry
        if telemetry is not None and callable(telemetry.sdk):
            yield partial(_resolved, container, type(telemetry))
        for lifespan in lifespans:
            yield partial(lifespan.open, container)
        yield partial(self._plan.open, container)


def _work(composition: CompositionConfig) -> BackgroundRun:
    if composition.background and not composition.workers:
        return background_run(composition)
    if len(composition.workers) == 1 and not composition.background:
        worker = composition.workers[0]
        if worker.routers:
            raise FeatureConfigurationError(
                "Use fastapi-canon worker for a worker with probe routers"
            )
        if worker.background:
            return BackgroundRun(
                worker.background, worker.grace_seconds, worker.leadership
            )
    raise FeatureConfigurationError(
        "Declare background groups or one Worker with background groups."
    )


def _check_declarations(composition: CompositionConfig) -> None:
    for feature in composition.all_features:
        if feature.routers or feature.exception_handlers or feature.mcp_mounts:
            raise FeatureConfigurationError(
                f"Feature {feature.name!r} has routes, handlers or MCP mounts. "
                "Move these declarations to the API composition."
            )
    for option in (
        "middleware",
        "outer_middleware",
        "websocket",
        "webrtc",
        "mcp",
        "router_factory",
        "request_logging",
    ):
        if getattr(composition, option):
            raise FeatureConfigurationError(
                f"Remove HTTP-only {option} from the standalone Application"
            )
    for integration in composition.all_integrations:
        if isinstance(integration, DatabaseIntegration | TelemetryIntegration):
            continue
        if type(integration).prepare is not Integration.prepare:
            raise FeatureConfigurationError(
                f"{type(integration).__name__} requires FastAPI. "
                "Use a provider or a feature lifespan."
            )


def _lifespans(
    composition: CompositionConfig, container: AsyncContainer
) -> Iterator[FeatureLifespan]:
    for feature in composition.all_features:
        if feature.lifespan is None:
            continue
        label = f"Standalone feature {feature.name!r} lifespan"
        lifespan = FeatureLifespan.declared(feature.name, feature.lifespan)
        dependencies = lifespan.injection.dependencies
        try:
            read_signature(feature.lifespan).bind(**dict(dependencies))
        except TypeError as error:
            raise FeatureConfigurationError(
                f"{label} accepts Inject[...] services without a FastAPI application. "
                f"Remove the application parameter: {error}"
            ) from error
        for _, dependency in dependencies:
            key = DependencyKey(dependency, DEFAULT_COMPONENT)
            if not background_dependency_available(container, key, Scope.APP):
                raise FeatureConfigurationError(
                    f"{label} cannot resolve {dependency!r} in APP scope. "
                    "Register an APP provider for the standalone composition."
                )
        yield lifespan


@asynccontextmanager
async def _resolved(container: AsyncContainer, service: type) -> AsyncGenerator[None]:
    await container.get(service)
    yield
