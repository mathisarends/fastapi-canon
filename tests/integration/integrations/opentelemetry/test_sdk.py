import asyncio
import json
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import (
    AbstractContextManager,
    asynccontextmanager,
    contextmanager,
    nullcontext,
)
from functools import partial
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest
from dishka import FromDishka, Provider, Scope, provide
from dishka.integrations.fastapi import inject
from fastapi import FastAPI
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from fastapi_canon import (
    Application,
    Background,
    Feature,
    Router,
    Service,
    export_contracts,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.logging import Logging
from fastapi_canon.integrations.opentelemetry import (
    Instrumentation,
    SdkProviders,
    Telemetry,
    service_resource,
)

if TYPE_CHECKING:
    import fastapi_canon as typing_only


def test_native_log_collection_is_separate_from_structured_logging() -> None:
    assert Telemetry().logs is False
    assert Telemetry(logs=True).logs is True


class RecordingSdk:
    def __init__(self) -> None:
        self.exporters: list[InMemorySpanExporter] = []
        self.events: list[str] = []

    @contextmanager
    def __call__(self) -> Iterator[SdkProviders]:
        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        self.exporters.append(exporter)
        self.events.append("enter")
        try:
            yield SdkProviders(tracer_provider=provider)
        finally:
            provider.shutdown()
            self.events.append("exit")

    def spans(self, entry: int = 0) -> tuple[ReadableSpan, ...]:
        return self.exporters[entry].get_finished_spans()

    def names(self, entry: int = 0) -> list[str]:
        return [span.name for span in self.spans(entry)]


class Audit:
    async def record(self) -> None:
        pass


class Connection:
    pass


class OrderRepository:
    async def get(self) -> str:
        return "order"


class BillingGateway:
    async def charge(self) -> None:
        pass


class Dependencies(Provider):
    audit = provide(Audit, scope=Scope.APP)
    repository = provide(OrderRepository, scope=Scope.REQUEST)

    @provide(scope=Scope.APP)
    async def connection(self, audit: Audit) -> AsyncIterator[Connection]:
        yield Connection()
        await audit.record()


def orders(**options: Any) -> Feature:
    router = Router()

    @router.get("/orders")
    @inject
    async def get_order(repository: FromDishka[OrderRepository]) -> str:
        return await repository.get()

    return Feature(
        name="orders",
        routers=[router],
        providers=[Dependencies],
        integrations=[
            Instrumentation(port=OrderRepository),
            Instrumentation(port=Audit),
        ],
        **options,
    )


def health() -> Feature:
    router = Router()

    @router.get("/orders")
    async def get_order() -> str:
        return "ok"

    return Feature(name="health", routers=[router])


def build(sdk: RecordingSdk, *features: Feature) -> FastAPI:
    return Application(
        features=features or [orders()],
        integrations=[Telemetry(sdk=sdk)],
    ).build(FastAPI())


async def get_orders(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/orders")
    assert response.status_code == 200


async def test_port_span_joins_the_request_trace() -> None:
    sdk = RecordingSdk()
    app = build(sdk)

    async with app.router.lifespan_context(app):
        await get_orders(app)

    spans = {span.name: span for span in sdk.spans()}
    server, port = spans["GET /orders"], spans["OrderRepository.get"]
    assert port.context is not None and server.context is not None
    assert port.context.trace_id == server.context.trace_id
    assert sdk.events == ["enter", "exit"]


async def test_borrowed_sdk_outlives_the_app_and_calls_its_finalizer() -> None:
    sdk = RecordingSdk()
    with sdk() as providers:
        options = Telemetry(
            sdk=providers, shutdown=lambda: sdk.events.append("finalize")
        )
        app = Application(features=[orders()], integrations=[options]).build(FastAPI())

        async with app.router.lifespan_context(app):
            await get_orders(app)

        assert sdk.events == ["enter", "finalize"]
        assert {"GET /orders", "OrderRepository.get"} <= set(sdk.names())
    assert sdk.events == ["enter", "finalize", "exit"]


async def test_app_without_providers_records_http_spans() -> None:
    sdk = RecordingSdk()
    app = build(sdk, health())

    async with app.router.lifespan_context(app):
        await get_orders(app)

    assert "GET /orders" in sdk.names()


async def test_each_app_owns_its_sdk_providers() -> None:
    sdk = RecordingSdk()
    telemetry = Telemetry(sdk=sdk)
    outer, inner = (
        Application(features=[orders()], integrations=[telemetry]).build(FastAPI())
        for _ in range(2)
    )

    async with outer.router.lifespan_context(outer):
        async with inner.router.lifespan_context(inner):
            pass
        await get_orders(outer)
        assert sdk.events == ["enter", "enter", "exit"]

    assert "GET /orders" in sdk.names(0)


async def test_sdk_closes_after_container_finalizers() -> None:
    sdk = RecordingSdk()
    app = build(sdk)

    async with app.router.lifespan_context(app):
        await app.state.dishka_container.get(Connection)

    assert sdk.names() == ["Audit.record"]
    assert sdk.events == ["enter", "exit"]


async def test_components_share_one_sdk() -> None:
    sdk = RecordingSdk()
    billing = Provider(scope=Scope.APP, component="billing")
    billing.provide(BillingGateway)
    feature = Feature(
        name="billing",
        providers=[billing],
        integrations=[Instrumentation(port=BillingGateway, component="billing")],
    )
    app = build(sdk, orders(), feature)

    async with app.router.lifespan_context(app):
        gateway = await app.state.dishka_container.get(
            BillingGateway, component="billing"
        )
        await gateway.charge()

    assert sdk.names() == ["BillingGateway.charge"]
    assert sdk.events == ["enter", "exit"]


async def test_failed_startup_exits_the_sdk() -> None:
    def fail() -> None:
        raise RuntimeError("startup failed")

    @asynccontextmanager
    async def failing(_app: FastAPI) -> AsyncIterator[None]:
        fail()
        yield

    sdk = RecordingSdk()
    app = build(sdk, orders(lifespan=failing))

    with pytest.raises(RuntimeError, match="startup failed"):
        async with app.router.lifespan_context(app):
            pass

    assert sdk.events == ["enter", "exit"]


def test_build_check_and_contract_export_do_not_enter_the_sdk() -> None:
    sdk = RecordingSdk()
    composition = Application(features=[orders()], integrations=[Telemetry(sdk=sdk)])
    app = composition.build(FastAPI())

    assert not composition.check(app).has_errors
    assert export_contracts(app)

    assert sdk.events == []


async def test_standalone_container_owns_the_sdk() -> None:
    sdk = RecordingSdk()
    composition = Application(features=[orders()], integrations=[Telemetry(sdk=sdk)])

    async with composition.container() as container:
        telemetry = await container.get(Telemetry)
        assert isinstance(telemetry.sdk, SdkProviders)
        assert isinstance(telemetry.sdk.tracer_provider, TracerProvider)

    assert sdk.events == ["enter", "exit"]


async def test_sdk_must_yield_sdk_providers() -> None:
    @contextmanager
    def wrong() -> Iterator[Any]:
        yield TracerProvider()

    app = Application(
        features=[orders()],
        integrations=[Telemetry(sdk=wrong)],
    ).build(FastAPI())

    with pytest.raises(FeatureConfigurationError, match="must yield SdkProviders"):
        async with app.router.lifespan_context(app):
            pass


def test_sdk_factory_owns_its_shutdown() -> None:
    with pytest.raises(FeatureConfigurationError, match="shutdown"):
        Telemetry(sdk=RecordingSdk(), shutdown=lambda: None)


@pytest.mark.parametrize(
    "option", ["connection_spans", "record_exceptions", "propagate_baggage", "exclude"]
)
def test_websocket_middleware_validates_settings(option: str) -> None:
    with pytest.raises(FeatureConfigurationError, match=option):
        Telemetry().websocket_middleware(**{option: cast(Any, "invalid")})


def test_sdk_rejects_a_string_instead_of_a_factory() -> None:
    with pytest.raises(
        FeatureConfigurationError, match="sdk must be SdkProviders, a factory or None"
    ):
        Telemetry(sdk="console")  # type: ignore[arg-type]  # Invalid on purpose.


async def test_factory_taking_the_service_shares_its_identity_with_logs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exporter = InMemorySpanExporter()

    @contextmanager
    def sdk(service: Service) -> Iterator[SdkProviders]:
        provider = TracerProvider(resource=service_resource(service))
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        try:
            yield SdkProviders(tracer_provider=provider)
        finally:
            provider.shutdown()

    app = Application(
        service=Service(name="orders", version="1.4.0", environment="prod"),
        features=[orders()],
        integrations=[Logging(), Telemetry(sdk=sdk)],
    ).build(FastAPI())

    async with app.router.lifespan_context(app):
        await get_orders(app)

    record = json.loads(capsys.readouterr().err.splitlines()[-1])
    attributes = exporter.get_finished_spans()[0].resource.attributes
    assert attributes["service.name"] == record["service"] == "orders"
    assert attributes["service.version"] == record["service_version"] == "1.4.0"
    assert attributes["deployment.environment.name"] == record["environment"] == "prod"
    assert attributes["service.instance.id"] == record["service_instance_id"]


def test_factory_taking_the_service_requires_one_on_the_composition() -> None:
    @contextmanager
    def sdk(service: Service) -> Iterator[SdkProviders]:
        yield SdkProviders()

    with pytest.raises(FeatureConfigurationError, match="pass service= to Application"):
        Application(integrations=[Telemetry(sdk=sdk)]).build(FastAPI())


@contextmanager
def _two_required(service: Service, endpoint: str) -> Iterator[SdkProviders]:
    yield SdkProviders()


@contextmanager
def _other_type(endpoint: str) -> Iterator[SdkProviders]:
    yield SdkProviders()


@contextmanager
def _keyword_only(*, service: Service) -> Iterator[SdkProviders]:
    yield SdkProviders()


@pytest.mark.parametrize(
    ("sdk", "parameter"),
    [
        pytest.param(_two_required, "endpoint", id="second-parameter"),
        pytest.param(_other_type, "endpoint", id="other-type"),
        pytest.param(_keyword_only, "service", id="keyword-only"),
    ],
)
def test_sdk_rejects_a_factory_that_requires_more_than_the_service(
    sdk: Any, parameter: str
) -> None:
    with pytest.raises(FeatureConfigurationError, match=f"sdk requires '{parameter}'"):
        Telemetry(sdk=sdk)


class ServiceSpy:
    def __init__(self) -> None:
        self.received: list[object] = []

    @contextmanager
    def optional(self, service: Service | None = None) -> Iterator[SdkProviders]:
        self.received.append(service)
        yield SdkProviders()

    @contextmanager
    def quoted(self, service: "Service") -> Iterator[SdkProviders]:
        self.received.append(service)
        yield SdkProviders()

    @contextmanager
    def hidden(self, service: "typing_only.Service") -> Iterator[SdkProviders]:
        self.received.append(service)
        yield SdkProviders()

    @contextmanager
    def unannotated(self, service) -> Iterator[SdkProviders]:  # type: ignore[no-untyped-def]  # Missing annotation under test.
        self.received.append(service)
        yield SdkProviders()

    @contextmanager
    def configured(self, service: Service, endpoint: str) -> Iterator[SdkProviders]:
        self.received.append((service, endpoint))
        yield SdkProviders()

    @contextmanager
    def defaults(self, endpoint: str = "local") -> Iterator[SdkProviders]:
        self.received.append(endpoint)
        yield SdkProviders()


_ORDERS = Service(name="orders")


@pytest.mark.parametrize(
    ("select", "received"),
    [
        pytest.param(lambda spy: spy.optional, _ORDERS, id="optional"),
        pytest.param(lambda spy: spy.quoted, _ORDERS, id="quoted"),
        pytest.param(lambda spy: spy.hidden, _ORDERS, id="unresolvable"),
        pytest.param(lambda spy: spy.unannotated, _ORDERS, id="unannotated"),
        pytest.param(
            lambda spy: partial(spy.configured, endpoint="remote"),
            (_ORDERS, "remote"),
            id="partial",
        ),
        pytest.param(lambda spy: spy.defaults, "local", id="other-default"),
    ],
)
async def test_sdk_factory_receives_the_service_it_declares(
    select: Callable[[ServiceSpy], Any], received: object
) -> None:
    spy = ServiceSpy()
    telemetry = Telemetry(sdk=select(spy))
    app = Application(service=_ORDERS, integrations=[telemetry]).build(FastAPI())

    async with app.router.lifespan_context(app):
        assert spy.received == [received]


@pytest.mark.skipif(
    sys.version_info < (3, 14), reason="Annotations are evaluated on definition"
)
def test_sdk_factory_may_import_its_annotations_for_type_checking_only() -> None:
    @contextmanager
    def sdk(service: typing_only.Service) -> Iterator[typing_only.Service]:
        yield service

    with pytest.raises(FeatureConfigurationError, match="pass service= to Application"):
        Application(integrations=[Telemetry(sdk=cast(Any, sdk))]).build(FastAPI())


def test_sdk_does_not_configure_websocket_middleware() -> None:
    with pytest.raises(FeatureConfigurationError, match="explicit providers"):
        Telemetry(sdk=RecordingSdk()).websocket_middleware()


@pytest.mark.parametrize(
    ("fail", "outcome"),
    [(False, nullcontext()), (True, pytest.raises(RuntimeError, match="work failed"))],
)
async def test_standalone_run_shuts_down_after_app_services(
    fail: bool, outcome: AbstractContextManager[object]
) -> None:
    events: list[str] = []

    async def resource() -> AsyncIterator[str]:
        yield "ready"
        events.append("released")

    class UseCase:
        def __init__(self, value: str) -> None:
            self.value = value

        async def __call__(self) -> None:
            events.append(self.value)
            if fail:
                raise RuntimeError("work failed")

    provider = Provider()
    provider.provide(resource, scope=Scope.APP)
    provider.provide(UseCase, scope=Scope.REQUEST)
    composition = Application(
        features=[Feature(name="jobs", providers=[provider])],
        integrations=[
            Telemetry(sdk=SdkProviders(), shutdown=lambda: events.append("shutdown"))
        ],
    )
    with outcome:
        await composition.run(UseCase)
    assert events == ["ready", "released", "shutdown"]


async def test_telemetry_shuts_down_after_the_jobs() -> None:
    background = Background()
    started = asyncio.Event()
    events: list[str] = []

    @background.listener()
    async def wait_for_work() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            events.append("stopped")

    composition = Application(
        integrations=[Telemetry(shutdown=lambda: events.append("shutdown"))],
        background=[background],
        grace_seconds=0,
    )
    app = composition.build()
    async with asyncio.timeout(5), app.router.lifespan_context(app):
        await started.wait()
    assert events == ["stopped", "shutdown"]


async def test_invalid_standalone_graph_shuts_down_once() -> None:
    events: list[str] = []

    class Broken(Provider):
        @provide(scope=Scope.APP)
        def dependency(self, missing: str) -> int:
            return len(missing)

    composition = Application(
        features=[Feature(name="jobs", providers=[Broken])],
        integrations=[Telemetry(shutdown=lambda: events.append("shutdown"))],
    )
    with pytest.raises(FeatureConfigurationError):
        async with composition.container():
            pytest.fail("invalid graph opened")
    assert events == ["shutdown"]


def test_sdk_rejects_the_providers_class() -> None:
    with pytest.raises(FeatureConfigurationError, match="SdkProviders"):
        Telemetry(sdk=cast(Any, SdkProviders))
