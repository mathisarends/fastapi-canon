from __future__ import annotations

from collections.abc import AsyncGenerator, Iterator, Sequence
from contextlib import AbstractContextManager, asynccontextmanager
from copy import copy
from functools import partial

from dishka import AsyncContainer
from fastapi import APIRouter, FastAPI

from fastapi_canon.diagnostics import CheckReport
from fastapi_canon.integration import Integration
from fastapi_canon.service import Service, as_service

from .application import Application
from .background import (
    DEFAULT_GRACE_SECONDS,
    Background,
    BackgroundPlan,
    DeclaredLeadership,
    Leadership,
    Option,
)
from .checks import check_process, prepare_composition
from .configuration import (
    CompositionConfig,
    OverrideSource,
    background_run,
    logging_context,
    without_routes,
)
from .feature import Feature
from .inputs import Database, Logging, Telemetry
from .lifespans import FeatureLifespan
from .process import Stage
from .reports import nested_routers
from .runtime import build_app, new_app, standalone_container
from .settings import sequence_items, unique_instances


class Worker:
    # smelt: ignore-next[complexity/excess-constructor-parameters] -- keep integration defaults visible to callers
    def __init__(
        self,
        service: str | Service,
        *,
        features: Sequence[Feature] = (),
        background: Sequence[Background[object]] = (),
        leadership: DeclaredLeadership | None = None,
        grace_seconds: Option[float] = DEFAULT_GRACE_SECONDS,
        routers: Sequence[APIRouter] = (),
        logging: Logging | None = None,
        database: Database | None = None,
        telemetry: Telemetry | None = None,
        integrations: Sequence[Integration] = (),
    ) -> None:
        self._service = as_service(service)
        owner = f"worker {self.name!r} routers"
        probes = sequence_items(routers, owner, kind="APIRouter")
        self.routers = unique_instances(probes, APIRouter, owner)
        self._leadership = (
            None if leadership is None else Leadership(leadership, worker=self.name)
        )
        self._application = Application(
            self._service,
            features=features,
            background=background,
            grace_seconds=grace_seconds,
            logging=logging,
            database=database,
            telemetry=telemetry,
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
        return without_routes(self._application, leadership=self._leadership)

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

    @property
    def failure(self) -> Exception | None:
        return self._plan.failure

    def logging(self) -> AbstractContextManager[None]:
        return logging_context(self._composition.logging, self._composition.service)

    @asynccontextmanager
    async def open(self) -> AsyncGenerator[AsyncContainer]:
        async with standalone_container(self._composition, self._stages) as container:
            yield container

    def _stages(self, container: AsyncContainer) -> Iterator[Stage]:
        telemetry = self._composition.telemetry
        if telemetry is not None and callable(telemetry.sdk):
            yield partial(_resolved, container, type(telemetry))
        for feature in self._composition.all_features:
            if feature.lifespan is not None:
                lifespan = FeatureLifespan.declared(feature.name, feature.lifespan)
                yield partial(lifespan.open, container)
        yield partial(self._plan.open, container)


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
