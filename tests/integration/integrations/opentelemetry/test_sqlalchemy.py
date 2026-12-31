import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager, nullcontext
from threading import Event
from typing import Any

import pytest
import sqlalchemy
from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.instrumentation.utils import suppress_instrumentation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import Gauge, Histogram, InMemoryMetricReader
from opentelemetry.trace import StatusCode
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import QueuePool

from fastapi_canon import Application, Feature
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.opentelemetry import SdkProviders, Telemetry
from fastapi_canon.integrations.opentelemetry.sqlalchemy import (
    SqlAlchemyEngines,
    instrument_sqlalchemy,
)
from tests.fixtures.lifetimes import cancelling
from tests.fixtures.telemetry import SpanCapture

type MeterReader = tuple[MeterProvider, InMemoryMetricReader]
type EngineFactory = Callable[..., Engine]


@pytest.fixture
def sqlite_engines() -> Iterator[EngineFactory]:
    created: list[Engine] = []

    def create(**options: Any) -> Engine:
        engine = create_engine("sqlite://", **options)
        created.append(engine)
        return engine

    yield create
    for engine in created:
        engine.dispose()


@pytest.fixture
async def async_engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine("sqlite+aiosqlite://")
    yield engine
    await engine.dispose()


@contextmanager
def listening(
    target: Any, identifier: str, listener: Callable[..., Any]
) -> Iterator[None]:
    event.listen(target, identifier, listener)
    try:
        yield
    finally:
        event.remove(target, identifier, listener)


@contextmanager
def releasing(release: Event) -> Iterator[None]:
    try:
        yield
    finally:
        release.set()


@pytest.mark.parametrize("capture_statement", [False, True])
def test_engine_local_queries_privacy_failure_and_cleanup(
    capture_statement: bool, meter_reader: MeterReader, sqlite_engines: EngineFactory
) -> None:
    factory = sqlalchemy.create_engine
    global_provider = trace.get_tracer_provider()
    first = sqlite_engines()
    other = sqlite_engines()
    meter, reader = meter_reader
    with SpanCapture() as capture:
        options = Telemetry(
            sdk=SdkProviders(tracer_provider=capture.provider, meter_provider=meter)
        )
        manager = instrument_sqlalchemy(
            first, options, capture_statement=capture_statement
        )
        with manager as bound:
            assert bound is first and sqlalchemy.create_engine is factory
            with other.connect() as connection:
                assert connection.scalar(text("select 2")) == 2
            assert not capture.spans
            with first.connect() as connection:
                assert (
                    connection.scalar(text("select 'secret-literal'"))
                    == "secret-literal"
                )
                with pytest.raises(OperationalError):
                    connection.execute(text("select * from secret_missing_table"))
            with (
                pytest.raises(FeatureConfigurationError, match="already"),
                instrument_sqlalchemy(first, options),
            ):
                pass
        with first.connect() as connection:
            assert connection.scalar(text("select 3")) == 3
        assert len(capture.spans) == 2
        success, failure = capture.spans
        assert ("secret-literal" in str(success.attributes)) is capture_statement
        assert failure.status.status_code is StatusCode.ERROR
        assert (
            failure.attributes is not None
            and failure.attributes["error.type"] == "OperationalError"
        )
        assert not failure.events
        assert ("secret_missing_table" in str(failure.attributes)) is capture_statement
        assert not trace.get_current_span().get_span_context().is_valid
        with capture.provider.get_tracer("owner").start_as_current_span("owner"):
            pass
        assert capture.one("owner").name == "owner"
        assert _query_count(reader) == 2
    assert trace.get_tracer_provider() is global_provider


def test_suppressed_queries_still_observe_pool_usage_and_detach_independently(
    meter_reader: MeterReader, sqlite_engines: EngineFactory
) -> None:
    first = sqlite_engines(poolclass=QueuePool)
    second = sqlite_engines(poolclass=QueuePool)
    meter, reader = meter_reader
    with SpanCapture() as capture:
        options = Telemetry(
            sdk=SdkProviders(tracer_provider=capture.provider, meter_provider=meter)
        )
        with instrument_sqlalchemy(second, options, pool_name="second"):
            with instrument_sqlalchemy(first, options, pool_name="first"):
                with suppress_instrumentation(), first.connect() as connection:
                    assert connection.scalar(text("select 1")) == 1
                    assert not capture.spans
                    assert _query_count(reader) == 0
                    assert _pool_values(reader)[("first", "used")] == 1
                values = _pool_values(reader)
                assert values[("first", "used")] == 0
                assert values[("first", "idle")] == 1
            with first.connect() as connection:
                assert connection.scalar(text("select 2")) == 2
            with second.connect() as connection:
                assert connection.scalar(text("select 3")) == 3
            assert len(capture.spans) == 1
            assert _query_count(reader) == 1
            assert ("first", "used") not in _pool_values(reader)
            assert _pool_values(reader)[("second", "idle")] == 1
        assert _pool_values(reader) == {}


@pytest.mark.parametrize(
    ("tracing", "metrics"), [(True, False), (False, True), (False, False)]
)
async def test_async_engine_independent_signals_and_borrowed_lifetime(
    tracing: bool, metrics: bool, meter_reader: MeterReader, async_engine: AsyncEngine
) -> None:
    engine = async_engine
    meter, reader = meter_reader
    with SpanCapture() as capture:
        options = Telemetry(
            sdk=SdkProviders(tracer_provider=capture.provider, meter_provider=meter),
            tracing=tracing,
            metrics=metrics,
        )
        async with asyncio.timeout(5):
            with instrument_sqlalchemy(engine, options):
                async with engine.connect() as connection:
                    assert await connection.scalar(text("select 1")) == 1
                    with pytest.raises(OperationalError):
                        await connection.execute(text("select * from absent_table"))
                assert not trace.get_current_span().get_span_context().is_valid
            async with engine.connect() as connection:
                assert await connection.scalar(text("select 2")) == 2
        assert len(capture.spans) == 2 * int(tracing)
        assert _query_count(reader) == 2 * int(metrics)


def test_engine_adapter_preserves_foreign_listeners_and_rejects_duplicate_pool_names(
    meter_reader: MeterReader, sqlite_engines: EngineFactory
) -> None:
    first = sqlite_engines()
    second = sqlite_engines()
    calls: list[str] = []

    def listener(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        calls.append(statement)

    meter, _ = meter_reader
    with (
        listening(first, "before_cursor_execute", listener),
        SpanCapture() as capture,
    ):
        options = Telemetry(
            sdk=SdkProviders(tracer_provider=capture.provider, meter_provider=meter)
        )
        with instrument_sqlalchemy(first, options):
            with (
                pytest.raises(
                    FeatureConfigurationError, match="pool_name must be unique"
                ),
                instrument_sqlalchemy(second, options),
            ):
                pass
            with first.connect() as connection:
                assert connection.scalar(text("select 1")) == 1
        with first.connect() as connection:
            assert connection.scalar(text("select 2")) == 2
        assert len(capture.spans) == 1
        assert calls == ["select 1", "select 2"]


async def test_async_query_cancellation_finishes_span_and_restores_context(
    async_engine: AsyncEngine,
) -> None:
    started = Event()
    release = Event()
    engine = async_engine

    def blocking_query() -> int:
        started.set()
        assert release.wait(timeout=3)
        return 1

    def connected(connection: Any, record: Any) -> None:
        connection.create_function("blocking_query", 0, blocking_query)

    with (
        listening(engine.sync_engine, "connect", connected),
        SpanCapture() as capture,
    ):
        options = Telemetry(
            sdk=SdkProviders(tracer_provider=capture.provider), metrics=False
        )
        async with asyncio.timeout(5):
            with instrument_sqlalchemy(engine, options):

                async def query() -> None:
                    async with engine.connect() as connection:
                        await connection.execute(text("select blocking_query()"))

                task = asyncio.create_task(query())
                async with cancelling(task):
                    with releasing(release):
                        assert await asyncio.to_thread(started.wait, 3)
                        task.cancel()
                        release.set()
                        with pytest.raises(asyncio.CancelledError):
                            await task
                async with engine.connect() as connection:
                    assert await connection.scalar(text("select 2")) == 2
                assert not trace.get_current_span().get_span_context().is_valid
        assert len(capture.spans) == 2
        assert capture.spans[0].status.status_code is StatusCode.UNSET
        assert not capture.spans[0].events


@pytest.mark.parametrize("pool_metrics", [False, True])
def test_adapter_reuses_configuration_with_fresh_engine_contexts(
    pool_metrics: bool, meter_reader: MeterReader, sqlite_engines: EngineFactory
) -> None:
    first = sqlite_engines(poolclass=QueuePool)
    second = sqlite_engines(poolclass=QueuePool)
    meter, reader = meter_reader
    with SpanCapture() as capture:
        options = Telemetry(
            sdk=SdkProviders(tracer_provider=capture.provider, meter_provider=meter)
        )
        engines = SqlAlchemyEngines(pool_name="backend", pool_metrics=pool_metrics)
        assert engines.accepts(type(first)) and engines.accepts(AsyncEngine)
        assert not engines.accepts(QueuePool)
        with (
            engines.instrument(first, options) as bound,
            first.connect() as connection,
        ):
            assert bound is first
            assert connection.scalar(text("select 1")) == 1
            assert _pool_values(reader) == (
                {("backend", "used"): 1, ("backend", "idle"): 0} if pool_metrics else {}
            )
        assert _pool_values(reader) == {}
        with (
            engines.instrument(second, options) as bound,
            second.connect() as connection,
        ):
            assert bound is second
            assert connection.scalar(text("select 2")) == 2
        assert _pool_values(reader) == {}
        with engines.instrument(first, options), first.connect() as connection:
            assert connection.scalar(text("select 3")) == 3
        with first.connect() as connection:
            assert connection.scalar(text("select 4")) == 4
        assert len(capture.spans) == 3
        assert _query_count(reader) == 3
        assert _pool_values(reader) == {}


@pytest.mark.parametrize("fail_startup", [False, True])
async def test_database_engine_is_instrumented_until_after_feature_cleanup(
    fail_startup: bool, meter_reader: MeterReader
) -> None:
    meter, reader = meter_reader
    pool_at_disposal: list[dict[tuple[str, str], int]] = []

    def disposed(engine: object) -> None:
        pool_at_disposal.append(_pool_values(reader))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = await app.state.dishka_container.get(AsyncEngine)
        event.listen(engine.sync_engine, "engine_disposed", disposed)
        try:
            async with engine.connect() as connection:
                assert await connection.scalar(text("select 1")) == 1
            if fail_startup:
                raise RuntimeError("feature startup failed")
            yield
        finally:
            async with engine.connect() as connection:
                assert await connection.scalar(text("select 2")) == 2

    with SpanCapture() as capture:
        database = Database(url="sqlite://")
        app = Application(
            features=[Feature(name="consumer", lifespan=lifespan)],
            integrations=[
                database,
                Telemetry(
                    sdk=SdkProviders(
                        tracer_provider=capture.provider, meter_provider=meter
                    ),
                    logs=False,
                    resources=[
                        SqlAlchemyEngines(pool_name="backend", capture_statement=True)
                    ],
                ),
            ],
        ).build(FastAPI())
        async with asyncio.timeout(10):
            with (
                pytest.raises(RuntimeError, match="feature startup failed")
                if fail_startup
                else nullcontext()
            ):
                async with app.router.lifespan_context(app):
                    assert _pool_values(reader) == {
                        ("backend", "used"): 0,
                        ("backend", "idle"): 1,
                    }
        statements = [
            span.attributes.get("db.query.text")
            for span in capture.spans
            if span.attributes is not None
        ]
        assert statements == ["BEGIN", "select 1", "BEGIN", "select 2"]
        assert pool_at_disposal == [{}]
        assert _pool_values(reader) == {}
        with capture.provider.get_tracer("owner").start_as_current_span("owner"):
            pass
        assert capture.one("owner").name == "owner"


def _query_count(reader: InMemoryMetricReader) -> int:
    data = reader.get_metrics_data()
    if data is None:
        return 0
    return sum(
        point.count
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == "db.client.operation.duration"
        and isinstance(metric.data, Histogram)
        for point in metric.data.data_points
    )


def _pool_values(reader: InMemoryMetricReader) -> dict[tuple[str, str], int]:
    data = reader.get_metrics_data()
    if data is None:
        return {}
    return {
        (
            str(point.attributes["db.client.connection.pool.name"]),
            str(point.attributes["db.client.connection.state"]),
        ): int(point.value)
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == "db.client.connection.count"
        and isinstance(metric.data, Gauge)
        for point in metric.data.data_points
        if point.attributes is not None
    }
