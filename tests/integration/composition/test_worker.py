import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager

import pytest
from dishka import Provider, Scope, provide
from fastapi import FastAPI

from fastapi_canon import (
    Application,
    Background,
    Error,
    Feature,
    Inject,
    Lost,
    Router,
    Worker,
    authenticated,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import Installer, Integration, IntegrationContext
from fastapi_canon.integrations.logging import JobLogging, Logging
from fastapi_canon.integrations.mcp import Mcp
from fastapi_canon.integrations.opentelemetry import SdkProviders, Telemetry
from fastapi_canon.integrations.webrtc import Peer, WebRTC
from fastapi_canon.testing import running


class Resource:
    pass


class Resources(Provider):
    resource = provide(Resource, scope=Scope.APP)


class LoginRequired(Exception):
    pass


class Customer:
    pass


class Order:
    def __init__(self, customer: Customer) -> None:
        self.customer = customer


class Orders(Provider):
    order = provide(Order, scope=Scope.REQUEST)


@authenticated(denied=Error(error=LoginRequired, status=401, code="login_required"))
def signed_in() -> Customer:
    raise LoginRequired


async def test_workers_and_api_own_independent_resources_and_hooks() -> None:
    seen: list[Resource] = []
    started = asyncio.Event()
    jobs = Background()

    @jobs.listener()
    async def work(resource: Inject[Resource]) -> None:
        seen.append(resource)
        started.set()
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
    api = Application(features=[shared, Feature(name="http", lifespan=unavailable)])
    runner = Worker("runner", features=[shared], background=[jobs])
    scheduler = Worker("scheduler", features=[shared], background=[jobs])
    async with asyncio.timeout(5), running(runner):
        await started.wait()
        started.clear()
        with pytest.raises(RuntimeError, match="API offline"):
            async with running(api.build()):
                pytest.fail("the API must not start")
        async with running(scheduler):
            await started.wait()
    assert len(set(seen)) == 3


async def test_a_worker_runs_a_feature_of_the_api_without_its_routes() -> None:
    entered: list[str] = []
    worked = asyncio.Event()
    jobs = Background()

    @asynccontextmanager
    async def router_lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        entered.append("router")
        yield

    @asynccontextmanager
    async def feature_lifespan(resource: Inject[Resource]) -> AsyncGenerator[None]:
        entered.append(type(resource).__name__)
        yield

    @jobs.listener()
    async def work() -> None:
        entered.append("job")
        worked.set()

    orders = Router(
        namespace="orders",
        prefix="/orders",
        lifespan=router_lifespan,
        requires=signed_in,
    )

    @orders.get("/mine")
    async def mine(order: Inject[Order]) -> str:
        return type(order).__name__

    @orders.ws.method()
    async def watch() -> int:
        return 1

    @orders.mcp.tool()
    async def find() -> int:
        return 1

    @orders.webrtc("/video")
    async def video() -> AsyncIterator[Peer]:
        raise NotImplementedError
        yield

    shared = Feature(
        name="orders",
        routers=[orders],
        providers=[Resources, Orders],
        exception_handlers={LookupError: pytest.fail},
        lifespan=feature_lifespan,
    )
    scheduler = Worker("scheduler", features=[shared], background=[jobs])
    assert scheduler.check().complete and not scheduler.check().issues
    async with asyncio.timeout(5), running(scheduler) as services:
        async with services.request(Customer()) as request:
            assert isinstance(await request.get(Order), Order)
        assert await services.get(Resource) is not None
        await worked.wait()
    assert entered == ["Resource", "job"]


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

    worker = Worker(
        "runner",
        features=[
            Feature(name="first", providers=[Services], lifespan=first),
            Feature(name="second", lifespan=second),
        ],
    )
    with pytest.raises(RuntimeError, match="not ready"):
        async with running(worker):
            pytest.fail("startup should fail")
    assert history == ["service", "opened service", "released", "closed"]


async def test_a_failed_listener_is_raised_after_an_orderly_shutdown() -> None:
    history: list[str] = []
    jobs = Background()

    @jobs.listener()
    async def listen() -> None:
        raise ConnectionError("broker disconnected")

    @asynccontextmanager
    async def connection() -> AsyncGenerator[None]:
        yield
        history.append("closed")

    worker = Worker(
        "runner",
        features=[Feature(name="queue", lifespan=connection)],
        background=[jobs],
    )
    with pytest.raises(ConnectionError, match="broker disconnected"):
        async with asyncio.timeout(5), running(worker):
            await asyncio.Event().wait()
    assert history == ["closed"]


async def test_leadership_stops_jobs_before_releasing_the_lock() -> None:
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

    jobs = Background(leadership=lock)

    @jobs.listener()
    async def run() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            events.append("stopped")

    worker = Worker("leader", background=[jobs])
    async with asyncio.timeout(4), running(worker):
        await started.wait()
        lost.set()
        await released.wait()
    assert events == ["stopped", "released"]


async def test_all_lifespan_bindings_are_checked_before_startup() -> None:
    started = asyncio.Event()

    @asynccontextmanager
    async def first() -> AsyncGenerator[None]:
        started.set()
        yield

    @asynccontextmanager
    async def second(resource: Inject[Resource]) -> AsyncGenerator[None]:
        yield

    worker = Worker(
        "runner",
        features=[
            Feature(name="ready", lifespan=first),
            Feature(name="queue", lifespan=second),
        ],
    )
    with pytest.raises(FeatureConfigurationError, match=r"queue.*Resource.*APP"):
        async with running(worker):
            pytest.fail("missing provider")
    assert not started.is_set()


@pytest.mark.parametrize(
    "routers",
    [pytest.param([], id="headless"), pytest.param([Router()], id="probed")],
)
async def test_a_lifespan_that_takes_an_application_is_rejected(
    routers: list[Router],
) -> None:
    @asynccontextmanager
    async def http(app: FastAPI) -> AsyncGenerator[None]:
        yield

    api = Feature(name="api", lifespan=http)
    worker = Worker("runner", features=[api], routers=routers)
    (issue,) = worker.check().issues
    assert (issue.code, issue.feature_names) == ("canon.providers.E005", ("api",))
    with pytest.raises(FeatureConfigurationError, match=r"api.*FastAPI.*Worker"):
        worker.build()
    with pytest.raises(FeatureConfigurationError, match=r"api.*FastAPI.*Worker"):
        async with running(worker):
            pytest.fail("the lifespan must not run")


@pytest.mark.parametrize(
    "routers",
    [pytest.param([], id="headless"), pytest.param([Router()], id="probed")],
)
def test_an_integration_that_installs_into_an_application_is_rejected(
    routers: list[Router],
) -> None:
    class Dashboard(Integration):
        def prepare(self, context: IntegrationContext) -> Installer | None:
            pytest.fail("a Worker must not install into an application")

    worker = Worker("runner", integrations=[Dashboard()], routers=routers)
    (issue,) = worker.check().issues
    assert issue.code == "canon.integrations.E002"
    assert "Dashboard" in issue.message
    with pytest.raises(FeatureConfigurationError, match=r"Dashboard.*FastAPI"):
        worker.build()


@pytest.mark.parametrize("integration", [Mcp(), WebRTC()])
def test_worker_rejects_http_integrations(integration: Integration) -> None:
    worker = Worker("runner", integrations=[integration])
    (issue,) = worker.check().issues
    assert issue.code == "canon.integrations.E002"
    assert type(integration).__name__ in issue.message


async def test_a_lifespan_without_parameters_runs_with_and_without_fastapi() -> None:
    history: list[str] = []

    @asynccontextmanager
    async def warm_up() -> AsyncGenerator[None]:
        history.append("opened")
        yield
        history.append("closed")

    cache = Feature(name="cache", lifespan=warm_up)
    for process in (
        Application(features=[cache]).build(),
        Worker("runner", features=[cache]),
        Worker("runner", features=[cache]).build(),
    ):
        history.clear()
        async with running(process):
            assert history == ["opened"]
        assert history == ["opened", "closed"]


@pytest.mark.parametrize(
    "telemetry",
    [
        pytest.param(Telemetry.disabled(), id="disabled"),
        pytest.param(Telemetry(operation_spans=False), id="no-operation-spans"),
        pytest.param(Telemetry(tracing=False), id="metrics-only"),
    ],
)
async def test_a_worker_starts_without_application_providers(
    telemetry: Telemetry,
) -> None:
    jobs = Background()
    started = asyncio.Event()

    @jobs.listener()
    async def listen() -> None:
        started.set()

    worker = Worker("runner", background=[jobs], integrations=[telemetry])
    async with asyncio.timeout(5), running(worker):
        await started.wait()


async def test_a_worker_owns_telemetry_for_the_feature_lifetime() -> None:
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

    worker = Worker(
        "runner",
        integrations=[Telemetry(sdk=sdk)],
        features=[Feature(name="jobs", lifespan=lifespan)],
    )
    async with running(worker):
        assert history == ["start", "feature"]
    assert history == ["start", "feature", "closed", "stop"]


def test_job_log_filters_must_name_a_job_of_the_worker() -> None:
    jobs = Background()

    @jobs.every(seconds=30)
    async def refresh() -> None:
        pass

    logs = Logging(jobs=JobLogging(exclude_success=[refresh]))
    assert (
        not Worker("scheduler", background=[jobs], integrations=[logs]).check().issues
    )
    (issue,) = Worker("runner", integrations=[logs]).check().issues
    assert issue.code == "canon.logging.E001"
    assert "jobs.exclude_success" in issue.message and "refresh" in issue.message
