from __future__ import annotations

from collections.abc import AsyncGenerator, Iterator, Sequence
from contextlib import (
    AbstractContextManager,
    ExitStack,
    asynccontextmanager,
    contextmanager,
    nullcontext,
)
from copy import copy
from functools import partial

from dishka import AsyncContainer
from fastapi import APIRouter, FastAPI

from fastapi_canon.diagnostics import CheckReport
from fastapi_canon.integrations.base import Integration, TelemetryIntegration
from fastapi_canon.service import Service, as_service

from .application import Application
from .background import (
    DEFAULT_GRACE_SECONDS,
    Background,
    BackgroundPlan,
    Option,
)
from .checks import check_process, prepare_composition
from .configuration import (
    CompositionConfig,
    OverrideSource,
    background_run,
    early_logging,
    logging_context,
    without_routes,
)
from .feature import Feature, feature_lifespans
from .process import Stage
from .reports import nested_routers
from .runtime import build_app, new_app, standalone_container
from .settings import find_integration, sequence_items, unique_instances


class Worker:
    def __init__(
        self,
        service: str | Service,
        *,
        features: Sequence[Feature] = (),
        background: Sequence[Background] = (),
        grace_seconds: Option[float] = DEFAULT_GRACE_SECONDS,
        routers: Sequence[APIRouter] = (),
        integrations: Sequence[Integration] = (),
    ) -> None:
        self._service = as_service(service)
        owner = f"worker {self.name!r} routers"
        probes = sequence_items(routers, owner, kind="APIRouter")
        self.routers = unique_instances(probes, APIRouter, owner)
        self._application = Application(
            name=self._service.name,
            version=self._service.version,
            environment=self._service.environment,
            features=features,
            background=background,
            grace_seconds=grace_seconds,
            integrations=integrations,
        )

    @property
    def name(self) -> str:
        return self._service.name

    @property
    def components(self) -> tuple[Feature | APIRouter, ...]:
        return (*self._application.features, *nested_routers(self.routers))

    @property
    def composition(self) -> CompositionConfig:
        return without_routes(self._application)

    def override(self, *sources: OverrideSource) -> Worker:
        worker = copy(self)
        worker._application = self._application.override(*sources)
        return worker

    def build(self) -> FastAPI:
        return build_app(self._app(), self.composition)

    def check(self) -> CheckReport:
        if not self.routers:
            return check_process(self.composition)
        return prepare_composition(self._app(), self.composition).report

    def _app(self) -> FastAPI:
        app = new_app(self._service, documented=bool(self.routers))
        for router in self.routers:
            app.include_router(router)
        return app


class WorkerProcess:
    def __init__(self, worker: Worker) -> None:
        self._composition = worker.composition
        self._plan = BackgroundPlan(
            background_run(self._composition), exits_on_failure=True
        )
        self._logging: ExitStack | None = None

    @property
    def failure(self) -> Exception | None:
        return self._plan.failure

    @contextmanager
    def logging(self) -> Iterator[None]:
        with ExitStack() as logging:
            logging.enter_context(early_logging(self._composition))
            self._logging = logging
            try:
                yield
            finally:
                self._logging = None

    @asynccontextmanager
    async def open(self) -> AsyncGenerator[AsyncContainer]:
        async with standalone_container(
            self._composition, self._stages, self._loaded_logging
        ) as container:
            yield container

    def _stages(self, container: AsyncContainer) -> Iterator[Stage]:
        telemetry = find_integration(
            self._composition.integrations, TelemetryIntegration
        )
        if telemetry is not None and telemetry.worker_service is not None:
            yield partial(_resolved, container, telemetry.worker_service)
        for lifespan in feature_lifespans(self._composition.features):
            yield partial(lifespan.open, container)
        yield partial(self._plan.open, container)

    def _loaded_logging(
        self, container: AsyncContainer
    ) -> AbstractContextManager[None]:
        context = logging_context(self._composition, container)
        if self._logging is None:
            return context
        self._logging.enter_context(context)
        return nullcontext()


@asynccontextmanager
async def open_worker(worker: Worker) -> AsyncGenerator[AsyncContainer]:
    process = WorkerProcess(worker)
    async with process.open() as container:
        yield container
    if process.failure is not None:
        raise process.failure


@asynccontextmanager
async def _resolved(container: AsyncContainer, service: type) -> AsyncGenerator[None]:
    await container.get(service)
    yield
