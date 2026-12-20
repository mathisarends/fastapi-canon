import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest
from dishka import Provider, Scope, provide
from fastapi import APIRouter as FastAPIRouter
from fastapi import FastAPI

from fastapi_canon import (
    APIRouter,
    Composition,
    Error,
    Feature,
    Inject,
    Workers,
    authenticated,
)
from fastapi_canon.errors import FeatureConfigurationError


async def test_workers_start_after_features_and_stop_before_app_services() -> None:
    history: list[str] = []
    started = asyncio.Event()
    workers = Workers()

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

    @workers.worker()
    async def listen(service: Inject[str]) -> None:
        history.append(service)
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            history.append("cancelled")

    router = FastAPIRouter(
        on_startup=[lambda: history.append("router ready")],
        on_shutdown=[lambda: history.append("router stopped")],
    )
    feature = Feature(
        name="listeners",
        routers=[router],
        providers=[Services],
        workers=[workers],
        lifespan=lifespan,
    )
    composition = Composition(features=[feature])
    assert not composition.check(FastAPI()).issues
    app = composition.build(FastAPI(), workers=True)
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
    workers = Workers()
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

    @workers.every(seconds=60 if signalled else 0.01, wakeup=lambda: wakeup)
    async def reconcile(number: Inject[int]) -> None:
        if signalled and number < 2:
            wakeup.set()
        if number == 0:
            raise RuntimeError("temporary failure")
        if number == 1:
            await asyncio.sleep(0)

    feature = Feature(name="leases", providers=[Services], workers=[workers])
    app = Composition(features=[feature]).build(FastAPI(), workers=True)
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await finished.wait()
    assert closed == opened == [0, 1, 2]


async def test_standalone_consumer_drains_and_bounds_concurrency() -> None:
    workers = Workers()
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

    @workers.consume(source, concurrency=2, poll_seconds=60)
    async def dispatch(value: int) -> None:
        received.append(value)
        if len(received) == 2:
            busy.set()
        await release.wait()

    feature = Feature(name="jobs", workers=[workers])
    composition = Composition(features=[feature])
    app = composition.build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await asyncio.sleep(0)
        assert received == []
    async with asyncio.timeout(3), asyncio.TaskGroup() as group:
        task = group.create_task(composition.run_workers())
        await busy.wait()
        assert pending == [3]
        release.set()
        await drained.wait()
        task.cancel()
    assert received == [1, 2, 3]


async def test_reservations_release_keys_on_failure_and_wake_during_claim() -> None:
    workers = Workers()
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

    @workers.consume(
        claim, key=lambda item: item, concurrency=2, poll_seconds=60, wakeup=wakeup
    )
    async def provision(item: int) -> None:
        attempts.append(item)
        if len(attempts) == 1:
            await finish.wait()
            raise RuntimeError("reservation failed")
        completed.set()

    feature = Feature(name="slots", workers=[workers], providers=[Services])
    app = Composition(features=[feature]).build(FastAPI(), workers=True)
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await completed.wait()
    assert claims[:4] == [frozenset(), frozenset(), frozenset({42}), frozenset()]
    assert attempts == [42, 42]


async def test_standalone_worker_failure_cancels_siblings() -> None:
    workers = Workers()
    running = asyncio.Event()
    stopped = asyncio.Event()

    @workers.worker()
    async def listener() -> None:
        running.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    @workers.worker()
    async def fail() -> None:
        await running.wait()
        raise RuntimeError("disconnected")

    feature = Feature(name="listeners", workers=[workers])
    async with asyncio.timeout(3):
        with pytest.RaisesGroup(RuntimeError):
            await Composition(features=[feature]).run_workers()
    assert stopped.is_set()


async def test_embedded_worker_failure_restarts_it_and_keeps_the_app_running() -> None:
    workers = Workers()
    restarted = asyncio.Event()
    starts: list[str] = []
    closed: list[str] = []

    class Services(Provider):
        @provide(scope=Scope.APP)
        async def service(self) -> AsyncGenerator[str]:
            yield "service"
            closed.append("service")

    @workers.worker()
    async def listen(service: Inject[str]) -> None:
        starts.append(service)
        if len(starts) == 1:
            raise RuntimeError("disconnected")
        restarted.set()

    feature = Feature(name="listeners", providers=[Services], workers=[workers])
    app = Composition(features=[feature]).build(FastAPI(), workers=True)
    async with asyncio.timeout(5), app.router.lifespan_context(app):
        await restarted.wait()
        assert closed == []
    assert starts == ["service", "service"]
    assert closed == ["service"]


async def test_failed_item_does_not_delay_the_next_claim() -> None:
    workers = Workers()
    pending = ["invalid", "valid"]
    handled = asyncio.Event()

    async def source() -> str | None:
        return pending.pop(0) if pending else None

    @workers.consume(source, poll_seconds=60)
    async def handle(item: str) -> None:
        if item == "invalid":
            raise RuntimeError("cannot handle item")
        handled.set()

    feature = Feature(name="jobs", workers=[workers])
    app = Composition(features=[feature]).build(FastAPI(), workers=True)
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await handled.wait()


async def test_failed_claim_backs_off_until_a_wakeup() -> None:
    workers = Workers()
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

    @workers.consume(source, concurrency=2, poll_seconds=60, wakeup=lambda: wakeup)
    async def handle(item: int) -> None:
        handled.set()

    feature = Feature(name="jobs", workers=[workers])
    app = Composition(features=[feature]).build(FastAPI(), workers=True)
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await failed.wait()
        for _ in range(20):
            await asyncio.sleep(0)
        assert claims == [0]
        wakeup.set()
        await handled.wait()


async def test_generator_source_settles_items_after_the_handler_scope() -> None:
    workers = Workers()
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

    @workers.consume(source, poll_seconds=60)
    async def handle(item: str, binding: Inject[int]) -> None:
        if item == "invalid":
            raise RuntimeError("cannot handle item")

    feature = Feature(name="jobs", providers=[Services], workers=[workers])
    app = Composition(features=[feature]).build(FastAPI(), workers=True)
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await drained.wait()
    assert history == [
        "scope closed",
        "rejected invalid",
        "scope closed",
        "acknowledged valid",
    ]


async def test_worker_rejects_request_scoped_dependency_before_startup() -> None:
    class Services(Provider):
        @provide(scope=Scope.REQUEST)
        def dependency(self) -> str:
            return "request"

    workers = Workers()

    @workers.worker()
    async def listen(value: Inject[str]) -> None:
        pass

    feature = Feature(name="jobs", providers=[Services], workers=[workers])
    composition = Composition(features=[feature])
    with pytest.raises(FeatureConfigurationError, match=r"listen.*APP"):
        composition.build(FastAPI())
    with pytest.raises(FeatureConfigurationError, match=r"listen.*APP"):
        await composition.run_workers()


def test_worker_rejects_a_service_that_requires_an_authenticated_request() -> None:
    class LoginRequired(Exception):
        pass

    class Account:
        pass

    @authenticated(error=Error(error=LoginRequired, status=401, code="login_required"))
    def login() -> Account:
        return Account()

    class Services(Provider):
        @provide(scope=Scope.REQUEST)
        def name(self, *, account: Account) -> str:
            return "owner"

    router = APIRouter(requires=login)

    @router.get("/me")
    async def me(name: Inject[str]) -> str:
        return name

    workers = Workers()

    @workers.every(seconds=60)
    async def reconcile(name: Inject[str]) -> None:
        pass

    feature = Feature(
        name="accounts", routers=[router], providers=[Services], workers=[workers]
    )
    with pytest.raises(FeatureConfigurationError, match=r"reconcile.*REQUEST"):
        Composition(features=[feature]).build(FastAPI(), workers=True)


def test_worker_rejects_missing_injection_annotation() -> None:
    workers = Workers()

    async def invalid(service: str) -> None:
        pass

    with pytest.raises(FeatureConfigurationError, match="Inject"):
        workers.every(seconds=1)(invalid)


def test_worker_group_cannot_be_started_twice_by_different_features() -> None:
    workers = Workers()
    composition = Composition(
        features=[
            Feature(name="inventory", workers=[workers]),
            Feature(name="leases", workers=[workers]),
        ]
    )
    with pytest.raises(FeatureConfigurationError, match="same worker group"):
        composition.build(FastAPI(), workers=True)


def test_rebuilding_app_cannot_change_worker_role() -> None:
    composition = Composition()
    app = composition.build(FastAPI(), workers=True)
    assert composition.build(app, workers=True) is app
    with pytest.raises(FeatureConfigurationError, match="different composition"):
        composition.build(app)


@pytest.mark.parametrize("seconds", [0.0, -1.0, float("nan"), float("inf")])
def test_invalid_reconciliation_delay(seconds: float) -> None:
    workers = Workers()
    with pytest.raises(ValueError, match="finite and positive"):
        workers.every(seconds=seconds)
