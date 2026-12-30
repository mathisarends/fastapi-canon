import asyncio
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager, contextmanager

import pytest
from dishka import Provider, Scope, provide
from fastapi import FastAPI

from fastapi_canon import Background, Composition, Feature, Inject, Lost, Router, Worker
from fastapi_canon.composition.standalone import StandaloneWorker
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations import JobLogging, Logging, Telemetry
from fastapi_canon.integrations.opentelemetry import SdkProviders


class Resource:
    pass


class Resources(Provider):
    resource = provide(Resource, scope=Scope.APP)


async def test_workers_and_api_own_independent_resources_and_hooks() -> None:
    seen: list[Resource] = []
    running = asyncio.Event()
    jobs = Background()

    @jobs.listener()
    async def work(resource: Inject[Resource]) -> None:
        seen.append(resource)
        running.set()
        await asyncio.Event().wait()

    @asynccontextmanager
    async def unavailable(
        app: FastAPI, resource: Inject[Resource]
    ) -> AsyncGenerator[None]:
        seen.append(resource)
        if seen:
            raise RuntimeError("API offline")
        yield

    shared = Feature(name="shared", providers=[Resources])
    api = Composition(features=[shared, Feature(name="http", lifespan=unavailable)])
    runner = StandaloneWorker(
        Composition(service="runner", features=[shared], background=[jobs])
    )
    scheduler = StandaloneWorker(
        Composition(service="scheduler", features=[shared], background=[jobs])
    )
    async with asyncio.timeout(5), runner.open():
        await running.wait()
        running.clear()
        app = api.build(FastAPI())
        with pytest.raises(RuntimeError, match="API offline"):
            async with app.router.lifespan_context(app):
                pytest.fail("the API must not start")
        async with scheduler.open():
            await running.wait()
    assert len(set(seen)) == 3


async def test_worker_closes_open_hooks_then_providers_on_failed_startup() -> None:
    history: list[str] = []

    class Services(Provider):
        @provide(scope=Scope.APP)
        async def service(self) -> AsyncGenerator[str]:
            history.append("service")
            yield "service"
            history.append("closed")

    @asynccontextmanager
    async def first(name: Inject[str]) -> AsyncGenerator[None]:
        history.append(f"opened {name}")
        try:
            yield
        finally:
            history.append("released")

    @asynccontextmanager
    async def second() -> AsyncGenerator[None]:
        if history:
            raise RuntimeError("not ready")
        yield

    worker = StandaloneWorker(
        Composition(
            features=[
                Feature(name="first", providers=[Services], lifespan=first),
                Feature(name="second", lifespan=second),
            ],
            background=[Background()],
        )
    )
    with pytest.raises(RuntimeError, match="not ready"):
        async with worker.open():
            pytest.fail("startup should fail")
    assert history == ["service", "opened service", "released", "closed"]


async def test_standalone_leadership_stops_jobs_before_releasing_lock() -> None:
    jobs = Background()
    started = asyncio.Event()
    released = asyncio.Event()
    lost = asyncio.Event()
    events: list[str] = []

    async def wait_for_loss() -> None:
        await lost.wait()

    @asynccontextmanager
    async def lock() -> AsyncGenerator[Lost]:
        try:
            yield wait_for_loss
        finally:
            events.append("released")
            released.set()

    @jobs.listener()
    async def run() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            events.append("stopped")

    worker = Worker("leader", background=[jobs], leadership=lock)
    target = StandaloneWorker(Composition(workers=[worker]))
    async with asyncio.timeout(4), target.open():
        await started.wait()
        lost.set()
        await released.wait()
    assert events == ["stopped", "released"]


async def test_all_standalone_lifespan_bindings_are_checked_before_startup() -> None:
    started = asyncio.Event()

    @asynccontextmanager
    async def first() -> AsyncGenerator[None]:
        started.set()
        yield

    @asynccontextmanager
    async def second(resource: Inject[Resource]) -> AsyncGenerator[None]:
        yield

    worker = StandaloneWorker(
        Composition(
            features=[
                Feature(name="ready", lifespan=first),
                Feature(name="queue", lifespan=second),
            ],
            background=[Background()],
        )
    )
    with pytest.raises(FeatureConfigurationError, match=r"queue.*Resource.*APP"):
        async with worker.open():
            pytest.fail("missing provider")
    assert not started.is_set()


async def test_http_lifespan_and_missing_services_fail_before_startup() -> None:
    @asynccontextmanager
    async def http(app: FastAPI) -> AsyncGenerator[None]:
        yield

    jobs = Background()
    api = Feature(name="api", lifespan=http)
    worker = StandaloneWorker(Composition(features=[api], background=[jobs]))
    with pytest.raises(FeatureConfigurationError, match=r"api.*Inject.*FastAPI"):
        async with worker.open():
            pytest.fail("HTTP lifespan must not run")

    @jobs.listener()
    async def run(service: Inject[Resource]) -> None:
        pytest.fail("dependency validation must run first")

    worker = StandaloneWorker(Composition(background=[jobs]))
    with pytest.raises(FeatureConfigurationError, match=r"Resource.*APP"):
        async with worker.open():
            pytest.fail("missing provider")


async def test_a_lifespan_without_parameters_runs_with_and_without_fastapi() -> None:
    history: list[str] = []
    jobs = Background()

    @asynccontextmanager
    async def warm_up() -> AsyncGenerator[None]:
        history.append("opened")
        yield
        history.append("closed")

    @jobs.listener()
    async def listen() -> None:
        await asyncio.Event().wait()

    composition = Composition(
        features=[Feature(name="cache", lifespan=warm_up)], background=[jobs]
    )
    app = composition.build(FastAPI())

    async with app.router.lifespan_context(app):
        assert history == ["opened"]
    async with StandaloneWorker(composition).open():
        assert history == ["opened", "closed", "opened"]
    assert history == ["opened", "closed"] * 2


def test_standalone_rejects_http_declarations() -> None:
    api = Feature(name="api", routers=[Router()])
    with pytest.raises(FeatureConfigurationError, match=r"api.*routes"):
        StandaloneWorker(Composition(features=[api], background=[Background()]))
    probes = Worker("queue", background=[Background()], routers=[Router()])
    with pytest.raises(FeatureConfigurationError, match="probe"):
        StandaloneWorker(Composition(workers=[probes]))
    with pytest.raises(FeatureConfigurationError, match="router_factory"):
        StandaloneWorker(Composition(prefix="/api", background=[Background()]))


@pytest.mark.parametrize(
    "telemetry",
    [
        pytest.param(Telemetry.disabled(), id="disabled"),
        pytest.param(Telemetry(operation_spans=False), id="no-operation-spans"),
        pytest.param(Telemetry(tracing=False), id="metrics-only"),
    ],
)
async def test_standalone_starts_without_application_providers(
    telemetry: Telemetry,
) -> None:
    jobs = Background()
    started = asyncio.Event()

    @jobs.listener()
    async def listen() -> None:
        started.set()

    worker = StandaloneWorker(Composition(background=[jobs], telemetry=telemetry))
    async with asyncio.timeout(5), worker.open():
        await started.wait()


async def test_standalone_owns_telemetry_for_the_feature_lifetime() -> None:
    history: list[str] = []

    @contextmanager
    def sdk() -> Iterator[SdkProviders]:
        history.append("start")
        try:
            yield SdkProviders()
        finally:
            history.append("stop")

    @asynccontextmanager
    async def lifespan() -> AsyncGenerator[None]:
        history.append("feature")
        yield
        history.append("closed")

    worker = StandaloneWorker(
        Composition(
            telemetry=Telemetry(sdk=sdk),
            features=[Feature(name="jobs", lifespan=lifespan)],
            background=[Background()],
        )
    )
    async with worker.open():
        assert history == ["start", "feature"]
    assert history == ["start", "feature", "closed", "stop"]


def test_standalone_job_filters_only_match_this_composition() -> None:
    jobs = Background()

    @jobs.every(seconds=30)
    async def refresh() -> None:
        pass

    logs = Logging(jobs=JobLogging(exclude_success=[refresh]))
    scheduler = Worker("scheduler", background=[jobs])
    StandaloneWorker(Composition(service="shop", workers=[scheduler], logging=logs))
    with pytest.raises(
        FeatureConfigurationError, match=r"jobs\.exclude_success.*refresh"
    ):
        StandaloneWorker(
            Composition(service="other", background=[Background()], logging=logs)
        )
