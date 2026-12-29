import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import pytest
import structlog
from dishka import Provider, Scope, provide
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_canon import (
    Background,
    Composition,
    Error,
    Feature,
    Inject,
    Router,
    Worker,
    authenticated,
    check_app,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations import Database, Logging

logger = structlog.get_logger(__name__)


async def test_background_tasks_start_after_features_and_stop_before_app_services() -> (
    None
):
    history: list[str] = []
    started = asyncio.Event()
    background = Background()

    class Services(Provider):
        @provide(scope=Scope.APP)
        async def service(self) -> AsyncGenerator[str]:
            history.append("open")
            yield "service"
            history.append("close")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        history.append("ready")
        yield
        history.append("stop")

    @background.listener()
    async def listen(service: Inject[str]) -> None:
        history.append(service)
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            history.append("cancelled")

    router = APIRouter(
        on_startup=[lambda: history.append("router ready")],
        on_shutdown=[lambda: history.append("router stopped")],
    )
    feature = Feature(
        name="listeners",
        routers=[router],
        providers=[Services],
        lifespan=lifespan,
    )
    composition = Composition(features=[feature], background=[background])
    assert not composition.check(FastAPI()).issues
    app = composition.build(FastAPI())
    assert history == []
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await started.wait()
        assert history == ["ready", "router ready", "open", "service"]
    assert history == [
        "ready",
        "router ready",
        "open",
        "service",
        "cancelled",
        "router stopped",
        "stop",
        "close",
    ]


@pytest.mark.parametrize("signalled", [False, True])
async def test_reconciliation_repeats_after_failure_in_a_fresh_scope(
    signalled: bool,
) -> None:
    background = Background()
    wakeup = asyncio.Event()
    finished = asyncio.Event()
    opened: list[int] = []
    closed: list[int] = []

    class Services(Provider):
        @provide(scope=Scope.REQUEST)
        async def binding(self) -> AsyncGenerator[int]:
            number = len(opened)
            opened.append(number)
            yield number
            closed.append(number)
            if number == 2:
                finished.set()

    @background.every(seconds=60 if signalled else 0.01, wakeup=lambda: wakeup)
    async def reconcile(number: Inject[int]) -> None:
        if signalled and number < 2:
            wakeup.set()
        if number == 0:
            raise RuntimeError("temporary failure")
        if number == 1:
            await asyncio.sleep(0)

    feature = Feature(name="leases", providers=[Services])
    app = Composition(features=[feature], background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await finished.wait()
    assert closed == opened == [0, 1, 2]


async def test_worker_consumer_drains_and_bounds_concurrency() -> None:
    background = Background()
    pending = [1, 2, 3]
    busy = asyncio.Event()
    release = asyncio.Event()
    drained = asyncio.Event()
    received: list[int] = []

    async def source() -> int | None:
        if not pending:
            drained.set()
            return None
        return pending.pop(0)

    @background.consume(source, concurrency=2, poll_seconds=60)
    async def dispatch(value: int) -> None:
        received.append(value)
        if len(received) == 2:
            busy.set()
        await release.wait()

    composition = Composition(workers=[Worker("jobs", background=[background])])
    api = composition.build(FastAPI())
    async with asyncio.timeout(3), api.router.lifespan_context(api):
        await asyncio.sleep(0)
        assert received == []
    worker = composition.worker("jobs")
    async with asyncio.timeout(3), worker.router.lifespan_context(worker):
        await busy.wait()
        assert pending == [3]
        release.set()
        await drained.wait()
    assert received == [1, 2, 3]


async def test_reservations_release_keys_on_failure_and_wake_during_claim() -> None:
    background = Background()
    claims: list[frozenset[int]] = []
    completed = asyncio.Event()
    finish = asyncio.Event()
    attempts: list[int] = []

    class Services(Provider):
        @provide(scope=Scope.APP)
        def signal(self) -> asyncio.Event:
            return asyncio.Event()

    def wakeup(signal: Inject[asyncio.Event]) -> asyncio.Event:
        return signal

    async def claim(
        in_flight: frozenset[int], signal: Inject[asyncio.Event]
    ) -> int | None:
        claims.append(in_flight)
        match len(claims):
            case 1:
                signal.set()
                return None
            case 2:
                return 42
            case 3:
                finish.set()
                return None
            case 4:
                return 42
            case _:
                return None

    @background.consume(
        claim, key=lambda item: item, concurrency=2, poll_seconds=60, wakeup=wakeup
    )
    async def provision(item: int) -> None:
        attempts.append(item)
        if len(attempts) == 1:
            await finish.wait()
            raise RuntimeError("reservation failed")
        completed.set()

    feature = Feature(name="slots", providers=[Services])
    app = Composition(features=[feature], background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await completed.wait()
    assert claims[:4] == [frozenset(), frozenset(), frozenset({42}), frozenset()]
    assert attempts == [42, 42]


async def test_standalone_task_failure_cancels_siblings() -> None:
    background = Background()
    running = asyncio.Event()
    stopped = asyncio.Event()

    @background.listener()
    async def listener() -> None:
        running.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            stopped.set()

    @background.listener()
    async def fail() -> None:
        await running.wait()
        raise RuntimeError("disconnected")

    composition = Composition(background=[background])
    async with asyncio.timeout(3), composition.container() as container:
        with pytest.RaisesGroup(RuntimeError):
            await background.run(container)
    assert stopped.is_set()


async def test_embedded_task_failure_restarts_it_and_keeps_the_app_running(
    capsys: pytest.CaptureFixture[str],
) -> None:
    background = Background()
    restarted = asyncio.Event()
    starts: list[str] = []
    closed: list[str] = []

    class Services(Provider):
        @provide(scope=Scope.APP)
        async def service(self) -> AsyncGenerator[str]:
            yield "service"
            closed.append("service")

    @background.listener()
    async def listen(service: Inject[str]) -> None:
        starts.append(service)
        if len(starts) == 1:
            raise RuntimeError("disconnected")
        restarted.set()

    feature = Feature(name="listeners", providers=[Services])
    app = Composition(
        service="api", logging=Logging(), features=[feature], background=[background]
    ).build(FastAPI())
    async with asyncio.timeout(5), app.router.lifespan_context(app):
        await restarted.wait()
        assert closed == []
    assert starts == ["service", "service"]
    assert closed == ["service"]
    failed, completed = map(json.loads, capsys.readouterr().err.splitlines())
    assert failed["event"] == "job.failed"
    assert "RuntimeError: disconnected" in failed["exception"]
    assert completed["event"] == "job.completed"
    assert failed["job_id"] != completed["job_id"]


async def test_failed_item_does_not_delay_the_next_claim(
    caplog: pytest.LogCaptureFixture,
) -> None:
    background = Background()
    pending = ["invalid", "valid"]
    handled = asyncio.Event()

    async def source() -> str | None:
        return pending.pop(0) if pending else None

    @background.consume(source, poll_seconds=60)
    async def handle(item: str) -> None:
        if item == "invalid":
            raise RuntimeError("cannot handle item")
        handled.set()

    app = Composition(background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await handled.wait()
    assert caplog.messages == [f"Consumer {handle.__qualname__} failed"]
    assert caplog.records[0].exc_info is not None


async def test_failed_claim_backs_off_until_a_wakeup(
    capsys: pytest.CaptureFixture[str],
) -> None:
    background = Background()
    wakeup = asyncio.Event()
    failed = asyncio.Event()
    handled = asyncio.Event()
    claims: list[int] = []

    async def source() -> int | None:
        claims.append(len(claims))
        if len(claims) == 1:
            failed.set()
            raise ConnectionError("queue unavailable")
        return 42 if len(claims) == 2 else None

    @background.consume(source, concurrency=2, poll_seconds=60, wakeup=lambda: wakeup)
    async def handle(item: int) -> None:
        handled.set()

    app = Composition(service="jobs", logging=Logging(), background=[background]).build(
        FastAPI()
    )
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await failed.wait()
        for _ in range(20):
            await asyncio.sleep(0)
        assert claims == [0]
        wakeup.set()
        await handled.wait()
    failure, completed = map(json.loads, capsys.readouterr().err.splitlines())
    assert failure["event"] == f"Consumer {handle.__qualname__} failed"
    assert "ConnectionError: queue unavailable" in failure["exception"]
    assert completed["event"] == "job.completed"
    assert failure["job_id"] != completed["job_id"]


async def test_generator_source_settles_items_after_the_handler_scope() -> None:
    background = Background()
    pending = ["invalid", "valid"]
    history: list[str] = []
    drained = asyncio.Event()

    class Services(Provider):
        @provide(scope=Scope.REQUEST)
        async def binding(self) -> AsyncGenerator[int]:
            yield 1
            history.append("scope closed")

    async def source() -> AsyncGenerator[str | None]:
        if not pending:
            drained.set()
            yield None
            return
        item = pending.pop(0)
        try:
            yield item
        except RuntimeError:
            history.append(f"rejected {item}")
            raise
        history.append(f"acknowledged {item}")

    @background.consume(source, poll_seconds=60)
    async def handle(item: str, binding: Inject[int]) -> None:
        if item == "invalid":
            raise RuntimeError("cannot handle item")

    feature = Feature(name="jobs", providers=[Services])
    app = Composition(features=[feature], background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await drained.wait()
    assert history == [
        "scope closed",
        "rejected invalid",
        "scope closed",
        "acknowledged valid",
    ]


async def test_one_event_is_acknowledged_after_all_matching_handlers_and_scope_exit() -> (
    None
):
    history: list[str] = []
    drained = asyncio.Event()
    opened = 0

    class Services(Provider):
        @provide(scope=Scope.APP)
        def events(self) -> list[str | int]:
            return ["alice", 42]

        @provide(scope=Scope.REQUEST)
        async def delivery(self) -> AsyncGenerator[int]:
            nonlocal opened
            opened += 1
            yield opened
            history.append("closed")

    async def claim(
        events: Inject[list[str | int]],
    ) -> AsyncGenerator[str | int | None]:
        if not events:
            drained.set()
            yield None
            return
        item = events.pop(0)
        yield item
        history.append(f"ack {item}")

    background = Background(source=claim)

    @background.on(str)
    async def welcome(name: str, delivery: Inject[int]) -> None:
        history.append(f"{delivery} welcome {name}")

    @background.on(int)
    async def archive(number: int, delivery: Inject[int]) -> None:
        history.append(f"{delivery} archive {number}")

    @background.on(str)
    async def audit(name: str, delivery: Inject[int]) -> None:
        history.append(f"{delivery} audit {name}")

    feature = Feature(name="accounts", providers=[Services])
    composition = Composition(features=[feature], background=[background])
    app = composition.build(FastAPI())
    async with asyncio.timeout(5), app.router.lifespan_context(app):
        await drained.wait()
    assert history == [
        "1 welcome alice",
        "1 audit alice",
        "closed",
        "ack alice",
        "2 archive 42",
        "closed",
        "ack 42",
    ]


async def test_unknown_and_failed_events_reach_source_without_acknowledgement() -> None:
    pending = [True, 1, 2]
    drained = asyncio.Event()
    history: list[str] = []

    async def claim() -> AsyncGenerator[int | None]:
        if not pending:
            drained.set()
            yield None
            return
        value = pending.pop(0)
        try:
            yield value
        except FeatureConfigurationError:
            history.append(f"unhandled {value}")
            raise
        except OSError:
            history.append(f"failed {value}")
            raise
        history.append(f"ack {value}")

    background = Background(source=claim)

    @background.on(int)
    async def send(value: int) -> None:
        if value == 1:
            raise OSError("mail provider offline")

    @background.on(int)
    async def record(value: int) -> None:
        history.append(f"sent {value}")

    app = Composition(background=[background]).build(FastAPI())
    async with asyncio.timeout(5), app.router.lifespan_context(app):
        await drained.wait()
    assert history == ["unhandled True", "failed 1", "sent 2", "ack 2"]


async def test_shutdown_drains_concurrent_deliveries_across_groups() -> None:
    reports = Background()
    scheduler = Background()
    started = asyncio.Event()
    scheduling = asyncio.Event()
    stopped = asyncio.Event()
    pending = [1, 2, 3]
    acknowledged: list[int] = []

    async def claim() -> AsyncGenerator[int]:
        item = pending.pop(0)
        yield item
        await stopped.wait()
        acknowledged.append(item)

    @reports.consume(claim, concurrency=2)
    async def report(item: int) -> None:
        if item == 2:
            started.set()
            await stopped.wait()

    @scheduler.listener()
    async def listen() -> None:
        scheduling.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    app = Composition(background=[reports, scheduler]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await started.wait()
        await scheduling.wait()
    assert sorted(acknowledged) == [1, 2]
    assert pending == [3]


async def test_shutdown_finishes_current_event_and_pass() -> None:
    sending = asyncio.Event()
    checking = asyncio.Event()
    listening = asyncio.Event()
    stopped = asyncio.Event()
    wakeup = asyncio.Event()
    history: list[str] = []
    passes: list[str] = []

    async def claim() -> AsyncGenerator[str]:
        history.append("claim")
        yield "alice"
        history.append("acknowledged")

    background = Background(source=claim)

    @background.on(str)
    async def send(recipient: str) -> None:
        sending.set()
        await stopped.wait()
        history.append(f"sent {recipient}")

    @background.on(str)
    async def audit(recipient: str) -> None:
        history.append(f"recorded {recipient}")

    @background.every(seconds=60, wakeup=lambda: wakeup)
    async def check() -> None:
        checking.set()
        await stopped.wait()
        wakeup.set()
        passes.append("finished")

    @background.listener()
    async def listen() -> None:
        listening.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    app = Composition(background=[background]).build(FastAPI(), grace_seconds=10)
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await listening.wait()
        await sending.wait()
        await checking.wait()
    assert history == ["claim", "sent alice", "recorded alice", "acknowledged"]
    assert passes == ["finished"]


async def test_shutdown_releases_a_late_claim_without_starting_a_delivery() -> None:
    claiming = asyncio.Event()
    history: list[str] = []

    async def claim() -> AsyncGenerator[str]:
        claiming.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            history.append("claim interrupted")
        try:
            yield "late"
        except asyncio.CancelledError:
            history.append("released")
            raise
        history.append("acknowledged")

    background = Background()

    @background.consume(claim)
    async def report(item: str) -> None:
        history.append(item)

    app = Composition(background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await claiming.wait()
    assert history == ["claim interrupted", "released"]


async def test_shutdown_returns_an_unfinished_event_to_the_source(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(
        logging.INFO, logger="fastapi_canon.composition.background_shutdown"
    )
    started = asyncio.Event()
    history: list[str] = []

    async def claim() -> AsyncGenerator[str]:
        try:
            yield "alice"
        except asyncio.CancelledError:
            history.append("released")
            raise
        history.append("acknowledged")

    background = Background(source=claim)

    @background.on(str)
    async def send(recipient: str) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            history.append(f"stopped {recipient}")

    app = Composition(background=[background]).build(FastAPI(), grace_seconds=0.01)
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await started.wait()
    assert history == ["stopped alice", "released"]
    assert any(
        "Cancelling 1" in msg and claim.__qualname__ in msg for msg in caplog.messages
    )


async def test_zero_grace_cancels_passes_in_every_group(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(
        logging.INFO, logger="fastapi_canon.composition.background_shutdown"
    )
    reports = Background()
    mail = Background()
    started = asyncio.Event()
    running: list[str] = []
    cancelled: list[str] = []

    async def work(name: str) -> None:
        running.append(name)
        if len(running) == 2:
            started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            cancelled.append(name)

    @reports.every(seconds=60)
    async def generate() -> None:
        await work("reports")

    @mail.every(seconds=60)
    async def notify() -> None:
        await work("mail")

    composition = Composition(
        background=[reports, mail],
    )
    app = composition.build(FastAPI(), grace_seconds=0)
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await started.wait()
    assert sorted(cancelled) == ["mail", "reports"]
    assert any(
        "Cancelling 2" in msg
        and generate.__qualname__ in msg
        and notify.__qualname__ in msg
        for msg in caplog.messages
    )


@pytest.mark.parametrize("seconds", [True, -1.0, float("nan"), float("inf")])
def test_invalid_background_grace_period(seconds: float) -> None:
    with pytest.raises(ValueError, match="grace_seconds"):
        Composition().build(FastAPI(), grace_seconds=seconds)


def test_event_registration_requires_a_source_and_at_least_one_handler() -> None:
    async def claim() -> str | None:
        return None

    empty = Background()
    with pytest.raises(FeatureConfigurationError, match="source"):
        empty.on(str)
    background = Background(source=claim)
    with pytest.raises(FeatureConfigurationError, match="handler"):
        Composition(background=[background]).build(FastAPI())


def test_preflight_validates_every_event_handler_without_reading_the_source() -> None:
    async def claim() -> str | None:
        pytest.fail("validation must not claim events")

    background = Background(source=claim)

    @background.on(str)
    async def first(event: str) -> None:
        pass

    @background.on(str)
    async def missing(event: str, service: Inject[float]) -> None:
        pass

    with pytest.raises(FeatureConfigurationError, match=r"missing.*REQUEST"):
        Composition(background=[background]).build(FastAPI())


def test_background_rejects_request_scoped_dependency_before_startup() -> None:
    class Services(Provider):
        @provide(scope=Scope.REQUEST)
        def dependency(self) -> str:
            return "request"

    background = Background()

    @background.listener()
    async def listen(value: Inject[str]) -> None:
        pass

    feature = Feature(name="jobs", providers=[Services])
    with pytest.raises(FeatureConfigurationError, match=r"listen.*APP"):
        Composition(features=[feature], background=[background]).build(FastAPI())


def test_background_rejects_a_service_that_requires_an_authenticated_request() -> None:
    class LoginRequired(Exception):
        pass

    class Account:
        pass

    @authenticated(denied=Error(error=LoginRequired, status=401, code="login_required"))
    def login() -> Account:
        return Account()

    class Services(Provider):
        @provide(scope=Scope.REQUEST)
        def name(self, *, account: Account) -> str:
            return "owner"

    router = Router(requires=login)

    @router.get("/me")
    async def me(name: Inject[str]) -> str:
        return name

    background = Background()

    @background.every(seconds=60)
    async def reconcile(name: Inject[str]) -> None:
        pass

    feature = Feature(
        name="accounts",
        routers=[router],
        providers=[Services],
    )
    with pytest.raises(FeatureConfigurationError, match=r"reconcile.*REQUEST"):
        Composition(features=[feature], background=[background]).build(FastAPI())


def test_background_rejects_missing_injection_annotation() -> None:
    background = Background()

    async def invalid(service: str) -> None:
        pass

    with pytest.raises(FeatureConfigurationError, match="Inject"):
        background.every(seconds=1)(invalid)


def test_one_process_cannot_start_a_background_group_twice() -> None:
    background = Background()
    with pytest.raises(FeatureConfigurationError, match=r"background\[1\] duplicates"):
        Composition(background=[background, background])
    with pytest.raises(FeatureConfigurationError, match=r"background\[1\] duplicates"):
        Worker("jobs", background=[background, background])


def test_disabled_jobs_need_no_database_in_a_partial_app() -> None:
    background = Background()

    @background.every(seconds=60)
    async def dispatch(session: Inject[AsyncSession]) -> None:
        pytest.fail("the test app does not run jobs")

    composition = Composition(
        features=[Feature(name="web"), Feature(name="shipping")],
        database=Database.for_test(),
        background=[background],
    )
    web = composition.for_test(features=["web"], database=None)
    app = web.build(FastAPI(), background=False)
    assert not check_app(app).has_errors
    assert web.build(app, background=False) is app
    assert web.check(FastAPI()).has_errors
    with pytest.raises(FeatureConfigurationError, match=r"dispatch.*AsyncSession"):
        web.build(FastAPI())


def test_rebuilding_app_cannot_change_background_role() -> None:
    background = Background()
    composition = Composition(background=[background])
    app = composition.build(FastAPI())
    assert composition.build(app, background=True, grace_seconds=5) is app
    with pytest.raises(FeatureConfigurationError, match="different composition"):
        composition.build(app, grace_seconds=10)
    with pytest.raises(FeatureConfigurationError, match="different composition"):
        composition.build(app, background=False)


@pytest.mark.parametrize("seconds", [0.0, -1.0, float("nan"), float("inf")])
def test_invalid_reconciliation_delay(seconds: float) -> None:
    background = Background()
    with pytest.raises(ValueError, match="finite and positive"):
        background.every(seconds=seconds)


async def test_each_claimed_item_logs_with_its_own_fields_until_it_settles(
    capsys: pytest.CaptureFixture[str],
) -> None:
    background = Background()
    pending = [1, 2]
    together = asyncio.Barrier(2)
    drained = asyncio.Event()

    async def source() -> AsyncGenerator[int | None]:
        if not pending:
            yield None
            return
        item = pending.pop(0)
        try:
            yield item
        finally:
            logger.info("run.settled", item=item)
            if item == 1:
                drained.set()

    @background.consume(source, concurrency=2, poll_seconds=60)
    async def execute(item: int) -> None:
        structlog.contextvars.bind_contextvars(run_id=f"run-{item}")
        await together.wait()
        logger.info("run.started", item=item)
        if item == 1:
            raise RuntimeError("run failed")

    composition = Composition(
        service="jobs",
        logging=Logging(),
        background=[background],
    )
    app = composition.build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await drained.wait()
        await asyncio.sleep(0)
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    first = [record for record in records if record.get("run_id") == "run-1"]
    second = [record for record in records if record.get("run_id") == "run-2"]
    assert [record["event"] for record in first] == [
        "run.started",
        "run.settled",
        "job.failed",
    ]
    assert [record["event"] for record in second] == [
        "run.started",
        "run.settled",
        "job.completed",
    ]
    assert first[2]["outcome"] == "error" and first[2]["duration_ms"] >= 0
    assert "RuntimeError: run failed" in first[2]["exception"]
    assert first[2]["logger"] == second[2]["logger"] == "fastapi_canon.operations.jobs"
    assert second[2]["outcome"] == "ok" and second[2]["duration_ms"] >= 0
    assert len(records) == len(first) + len(second)
    assert {record["job_name"] for record in records} == {execute.__qualname__}
    (first_id,) = {record["job_id"] for record in first}
    (second_id,) = {record["job_id"] for record in second}
    assert first_id != second_id


async def test_each_pass_logs_in_a_fresh_context_including_its_failure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    background = Background()
    finished = asyncio.Event()
    passes: list[int] = []

    @background.every(seconds=0.01)
    async def reconcile() -> None:
        passes.append(len(passes))
        logger.info("pass.started")
        if len(passes) == 1:
            structlog.contextvars.bind_contextvars(stale=True)
            raise RuntimeError("temporary failure")
        finished.set()
        await asyncio.Event().wait()

    composition = Composition(
        service="jobs",
        logging=Logging(),
        background=[background],
    )
    app = composition.build(FastAPI(), grace_seconds=0)
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await finished.wait()
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    started, failure, restarted, cancelled = [r for r in records if "job_id" in r]
    assert failure["event"] == "job.failed" and failure["job_id"] == started["job_id"]
    assert cancelled["event"] == "job.cancelled"
    assert cancelled["job_id"] == restarted["job_id"]
    assert "RuntimeError: temporary failure" in failure["exception"]
    assert failure["level"] == "error" and failure["outcome"] == "error"
    assert started["job_id"] != restarted["job_id"]
    assert failure["stale"] is True and "stale" not in restarted


async def test_job_level_leaves_other_operation_records_visible(
    capsys: pytest.CaptureFixture[str],
) -> None:
    background = Background()
    finished = asyncio.Event()
    wakeup = asyncio.Event()
    attempts = iter((False, True))

    @background.every(seconds=60, wakeup=lambda: wakeup)
    async def poll() -> None:
        if not next(attempts):
            wakeup.set()
            raise RuntimeError("offline")
        finished.set()

    logs = Logging(overrides={"fastapi_canon.operations.jobs": "WARNING"})
    app = Composition(service="api", logging=logs, background=[background]).build(
        FastAPI()
    )
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await finished.wait()
        logging.getLogger("fastapi_canon.operations").info("sse.stream.completed")
    failure, stream = map(json.loads, capsys.readouterr().err.splitlines())
    assert stream["event"] == "sse.stream.completed"
    assert failure["event"] == "job.failed"
    assert "RuntimeError: offline" in failure["exception"]


class UploadArrived(asyncio.Event):
    pass


async def test_event_subclass_wakeup_is_the_instance_request_handlers_set() -> None:
    background = Background()
    pending: list[str] = []
    idle, processed = asyncio.Event(), asyncio.Event()

    class Signals(Provider):
        arrived = provide(UploadArrived, scope=Scope.APP)

    async def claim() -> str | None:
        if pending:
            return pending.pop()
        idle.set()
        return None

    @background.consume(claim, poll_seconds=60, wakeup=UploadArrived)
    async def process(upload: str) -> None:
        processed.set()

    router = Router()

    @router.post("/uploads")
    async def upload(arrived: Inject[UploadArrived]) -> None:
        pending.append("report")
        arrived.set()

    feature = Feature(
        name="uploads",
        routers=[router],
        providers=[Signals],
    )
    app = Composition(features=[feature], background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await idle.wait()
        async with AsyncClient(
            transport=ASGITransport(app), base_url="http://test"
        ) as client:
            assert (await client.post("/uploads")).status_code == 200
        await processed.wait()
    assert not pending


@pytest.mark.parametrize("wakeup", [asyncio.Event, asyncio.Lock])
def test_wakeup_rejects_a_class_that_is_not_an_event_subclass(wakeup: type) -> None:
    background = Background()
    with pytest.raises(FeatureConfigurationError, match="subclass"):
        background.every(seconds=1, wakeup=wakeup)


def test_event_subclass_wakeup_requires_a_provider() -> None:
    background = Background()

    @background.every(seconds=60, wakeup=UploadArrived)
    async def refresh() -> None:
        pass

    composition = Composition(background=[background])
    with pytest.raises(FeatureConfigurationError, match=r"UploadArrived.*APP"):
        composition.build(FastAPI())
    (issue,) = composition.check(FastAPI()).issues
    assert "UploadArrived" in issue.message


@dataclass(frozen=True, slots=True)
class SyncSettings:
    refresh_seconds: float
    workers: int


def refresh_interval(settings: Inject[SyncSettings]) -> float | None:
    return settings.refresh_seconds or None


def workers(settings: Inject[SyncSettings]) -> int | None:
    return settings.workers or None


def settings_provider(settings: SyncSettings) -> Provider:
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: settings, provides=SyncSettings)
    return provider


async def test_interval_and_concurrency_are_read_from_injected_settings() -> None:
    background = Background()
    items = [1, 2]
    passes: list[int] = []
    started: list[int] = []
    repeated, together = asyncio.Event(), asyncio.Event()

    @background.every(seconds=refresh_interval)
    async def refresh() -> None:
        passes.append(len(passes))
        if len(passes) == 2:
            repeated.set()

    async def claim() -> int | None:
        return items.pop() if items else None

    @background.consume(claim, concurrency=workers, poll_seconds=refresh_interval)
    async def run(item: int) -> None:
        started.append(item)
        if len(started) == 2:
            together.set()
        await together.wait()

    feature = Feature(
        name="sync",
        providers=[settings_provider(SyncSettings(refresh_seconds=0.01, workers=2))],
    )
    app = Composition(features=[feature], background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await repeated.wait()
        await together.wait()
    assert sorted(started) == [1, 2]


async def test_option_returning_none_disables_only_its_handler(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="fastapi_canon.composition.background")
    background = Background()
    started: list[str] = []
    ran = asyncio.Event()

    @background.every(seconds=refresh_interval)
    async def refresh() -> None:
        started.append("refresh")

    async def claim() -> int | None:
        return 1

    @background.consume(claim, concurrency=workers)
    async def run(item: int) -> None:
        started.append("run")

    @background.every(seconds=60)
    async def kept() -> None:
        started.append("kept")
        ran.set()

    feature = Feature(
        name="sync",
        providers=[settings_provider(SyncSettings(refresh_seconds=0, workers=0))],
    )
    app = Composition(features=[feature], background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await ran.wait()
    assert started == ["kept"]
    disabled = [record.getMessage() for record in caplog.records]
    assert [message.count("disabled") for message in disabled] == [1, 1]
    assert "refresh" in disabled[0] and "run" in disabled[1]


def test_option_dependencies_are_checked_before_startup() -> None:
    background = Background()

    @background.every(seconds=refresh_interval)
    async def refresh() -> None:
        pass

    with pytest.raises(FeatureConfigurationError, match=r"refresh_interval.*APP"):
        Composition(background=[background]).build(FastAPI())


async def test_resolved_option_is_validated_when_the_app_starts() -> None:
    background = Background()

    @background.every(seconds=lambda: -1.0)
    async def refresh() -> None:
        pass

    app = Composition(background=[background]).build(FastAPI())
    with pytest.raises(ValueError, match="finite and positive"):
        async with app.router.lifespan_context(app):
            pass


def test_option_factory_must_be_synchronous() -> None:
    async def interval() -> float | None:
        return 1.0

    with pytest.raises(FeatureConfigurationError, match="synchronous"):
        Background().every(seconds=interval)


@dataclass(frozen=True, slots=True)
class JobSettings:
    concurrency: int
    poll: float
    refresh: float | None
    grace: float


def job_settings(settings: JobSettings, scope: Scope = Scope.APP) -> Provider:
    provider = Provider(scope=scope)
    provider.provide(lambda: settings, provides=JobSettings)
    return provider


async def test_settings_fields_resolve_per_runtime_after_overrides() -> None:
    jobs = Background(settings=JobSettings)
    calls: list[int] = []
    started = asyncio.Event()
    release = asyncio.Event()
    refreshed = asyncio.Event()

    async def claim() -> int:
        return len(calls)

    @jobs.consume(
        claim, concurrency=jobs.settings.concurrency, poll_seconds=jobs.settings.poll
    )
    async def execute(item: int, settings: Inject[JobSettings]) -> None:
        calls.append(item)
        if len(calls) == settings.concurrency:
            started.set()
        await release.wait()

    @jobs.every(seconds=jobs.settings.refresh)
    async def refresh() -> None:
        refreshed.set()

    feature = Feature(name="jobs", providers=[job_settings(JobSettings(1, 1, None, 0))])
    worker = Worker("runner", background=[jobs], grace_seconds=jobs.settings.grace)
    production = Composition(features=[feature], workers=[worker])
    override = production.override(job_settings(JobSettings(2, 1, 30, 0)))
    app = production.worker("runner")
    other = override.worker("runner")
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await started.wait()
    assert len(calls) == 1
    assert not refreshed.is_set()
    started.clear()
    calls.clear()
    async with asyncio.timeout(3), other.router.lifespan_context(other):
        await started.wait()
        await refreshed.wait()
    assert len(calls) == 2


@pytest.mark.parametrize("scope", [None, Scope.REQUEST])
def test_field_must_have_an_app_provider(scope: Scope | None) -> None:
    jobs = Background(settings=JobSettings)

    @jobs.every(seconds=jobs.settings.refresh)
    async def update() -> None:
        pass

    providers = [job_settings(JobSettings(1, 1, None, 0), scope)] if scope else []
    feature = Feature(name="jobs", providers=providers)
    with pytest.raises(
        FeatureConfigurationError, match=r"update seconds.*JobSettings.refresh.*APP"
    ):
        Composition(features=[feature], background=[jobs]).build(FastAPI())


@pytest.mark.parametrize(
    ("setting", "expected"),
    [
        pytest.param(
            JobSettings(-4321, 1, None, 0),
            r"do_work concurrency.*JobSettings.concurrency",
            id="capacity",
        ),
        pytest.param(
            JobSettings(1, -4321, None, 0),
            r"do_work poll_seconds.*JobSettings.poll",
            id="poll",
        ),
        pytest.param(
            JobSettings(1, 1, None, -4321),
            r"runner.*grace_seconds.*JobSettings.grace",
            id="grace",
        ),
    ],
)
async def test_invalid_field_diagnostic_names_job_and_omits_values(
    setting: JobSettings, expected: str
) -> None:
    jobs = Background(settings=JobSettings)

    async def claim() -> int:
        pytest.fail("options must be validated before claiming")

    @jobs.consume(
        claim, concurrency=jobs.settings.concurrency, poll_seconds=jobs.settings.poll
    )
    async def do_work(item: int) -> None:
        pass

    worker = Worker("runner", background=[jobs], grace_seconds=jobs.settings.grace)
    feature = Feature(name="jobs", providers=[job_settings(setting)])
    app = Composition(features=[feature], workers=[worker]).worker("runner")
    with pytest.raises(FeatureConfigurationError, match=expected) as failure:
        async with app.router.lifespan_context(app):
            pytest.fail("invalid options should fail startup")
    assert "4321" not in str(failure.value)


def test_settings_are_not_constructed_for_checks_or_contract_export() -> None:
    jobs = Background(settings=JobSettings)

    @jobs.every(seconds=jobs.settings.refresh)
    async def refresh() -> None:
        pass

    def load() -> JobSettings:
        pytest.fail("settings resolved before startup")

    provider = Provider(scope=Scope.APP)
    provider.provide(load)
    feature = Feature(name="jobs", providers=[provider])
    composition = Composition(features=[feature], background=[jobs])
    assert not composition.check(FastAPI()).issues
    app = composition.build(FastAPI())
    assert app.openapi()["paths"] == {}


def test_background_requires_a_declared_settings_type_for_references() -> None:
    with pytest.raises(FeatureConfigurationError, match="settings="):
        _ = Background().settings
