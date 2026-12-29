from collections.abc import AsyncGenerator, Iterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any

from dishka import DEFAULT_COMPONENT, AsyncContainer, DependencyKey, Scope

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import (
    DatabaseIntegration,
    Integration,
    TelemetryIntegration,
)

from .background import BackgroundPlan, BackgroundRun
from .configuration import CompositionConfig, background_run
from .lifespans import DeclaredLifespan, lifespan_injection, read_signature
from .log_references import check_references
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
        async with (
            standalone_container(self._composition) as container,
            AsyncExitStack() as stack,
        ):
            self._plan.validate(container)
            hooks = tuple(_hooks(self._composition, container))
            telemetry = self._composition.telemetry
            if telemetry is not None and callable(telemetry.sdk):
                await container.get(type(telemetry))
            for hook in hooks:
                await hook.enter(stack, container)
            async with self._plan.open(container):
                yield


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
                f"Remove HTTP-only {option} from the standalone Composition"
            )
    for integration in composition.all_integrations:
        if isinstance(integration, DatabaseIntegration | TelemetryIntegration):
            continue
        if type(integration).prepare is not Integration.prepare:
            raise FeatureConfigurationError(
                f"{type(integration).__name__} requires FastAPI. "
                "Use a provider or a feature lifespan."
            )


@dataclass(frozen=True, slots=True)
class _Hook:
    lifespan: DeclaredLifespan
    dependencies: tuple[tuple[str, Any], ...]

    async def enter(self, stack: AsyncExitStack, container: AsyncContainer) -> None:
        services = {
            name: await container.get(dependency)
            for name, dependency in self.dependencies
        }
        await stack.enter_async_context(self.lifespan(**services))


def _hooks(
    composition: CompositionConfig, container: AsyncContainer
) -> Iterator[_Hook]:
    for feature in composition.all_features:
        if feature.lifespan is None:
            continue
        label = f"Standalone feature {feature.name!r} lifespan"
        injection = lifespan_injection(feature.lifespan, feature_name=feature.name)
        try:
            read_signature(feature.lifespan).bind(**dict(injection.dependencies))
        except TypeError as error:
            raise FeatureConfigurationError(
                f"{label} accepts Inject[...] services without a FastAPI application. "
                f"Remove the application parameter: {error}"
            ) from error
        for _, dependency in injection.dependencies:
            key = DependencyKey(dependency, DEFAULT_COMPONENT)
            if not background_dependency_available(container, key, Scope.APP):
                raise FeatureConfigurationError(
                    f"{label} cannot resolve {dependency!r} in APP scope. "
                    "Register an APP provider for the standalone composition."
                )
        yield _Hook(feature.lifespan, injection.dependencies)
