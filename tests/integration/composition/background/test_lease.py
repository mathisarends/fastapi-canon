import asyncio
import json
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import pytest
from dishka import Provider, Scope
from fastapi import FastAPI

from fastapi_canon import Application, Background, Feature, Inject, Lease, ref
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.integrations.logging import Logging


class Queue:
    def __init__(self, *items: str) -> None:
        self._items = list(items)
        self.settled: list[tuple[str, str]] = []
        self.changed = asyncio.Event()

    async def claim(self) -> AsyncGenerator[str | None]:
        item = self._items.pop(0) if self._items else None
        if item is None:
            yield None
            return
        outcome = "cancelled"
        try:
            yield item
            outcome = "done"
        except Exception:
            outcome = "failed"
            raise
        finally:
            self.settled.append((item, outcome))
            self.changed.set()


async def test_renewals_outlive_the_ttl_and_a_failed_attempt() -> None:
    background = Background()
    queue = Queue("report")
    renewed: list[tuple[str, int]] = []
    outlived, finished = asyncio.Event(), asyncio.Event()
    scopes = iter(range(100))
    provider = Provider(scope=Scope.REQUEST)
    provider.provide(lambda: next(scopes), provides=int)

    async def renew(item: str, scope: Inject[int]) -> bool:
        renewed.append((item, scope))
        if len(renewed) == 2:
            raise ConnectionError("database restarted")
        if len(renewed) == 5:
            outlived.set()
        return True

    @background.consume(queue.claim, lease=Lease(renew, ttl_seconds=0.6))
    async def build(item: str) -> None:
        await outlived.wait()
        finished.set()

    feature = Feature(name="reports", providers=[provider])
    app = Application(features=[feature], background=[background]).build(FastAPI())
    async with asyncio.timeout(5), app.router.lifespan_context(app):
        await finished.wait()
    assert queue.settled == [("report", "done")]
    assert renewed == [("report", scope) for scope in range(5)]


async def test_refused_renewal_cancels_the_item_and_claims_the_next(
    capsys: pytest.CaptureFixture[str],
) -> None:
    background = Background()
    queue = Queue("taken", "next")
    finished = asyncio.Event()

    async def renew(item: str) -> bool:
        return item != "taken"

    @background.consume(queue.claim, lease=Lease(renew, ttl_seconds=0.03))
    async def build(item: str) -> None:
        if item == "taken":
            await asyncio.Event().wait()
        finished.set()

    app = Application(
        service="reports", background=[background], integrations=[Logging()]
    ).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await finished.wait()
    assert queue.settled == [("taken", "cancelled"), ("next", "done")]
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    events = [item["event"] for item in records if "outcome" in item]
    assert events == ["job.cancelled", "job.completed"]


async def _unreachable(item: str) -> bool:
    raise ConnectionError(item)


async def _hanging(item: str) -> bool:
    await asyncio.Event().wait()
    return True


async def _forgotten_result(item: str) -> Any:
    pass


@pytest.mark.parametrize(
    ("renew", "expected"),
    [
        pytest.param(_unreachable, "ConnectionError: stale", id="unreachable"),
        pytest.param(_hanging, "TimeoutError", id="hanging"),
        pytest.param(_forgotten_result, "must return a bool", id="no-result"),
    ],
)
async def test_item_is_cancelled_once_the_ttl_passes_without_a_renewal(
    renew: Callable[[str], Awaitable[bool]],
    expected: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    background = Background()
    queue = Queue("stale")
    cancelled = asyncio.Event()

    @background.consume(queue.claim, lease=Lease(renew, ttl_seconds=0.09))
    async def build(item: str) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    app = Application(background=[background]).build(FastAPI())
    with caplog.at_level(logging.WARNING):
        async with asyncio.timeout(3), app.router.lifespan_context(app):
            await cancelled.wait()
    assert queue.settled == [("stale", "cancelled")]
    assert "before its lease of 0.09 seconds expired" in caplog.text
    assert expected in caplog.text


async def test_hanging_renewal_is_abandoned_and_retried() -> None:
    background = Background()
    queue = Queue("report")
    attempts: list[str] = []
    retried = asyncio.Event()

    async def renew(item: str) -> bool:
        attempts.append(item)
        if len(attempts) == 1:
            await asyncio.Event().wait()
        retried.set()
        return True

    @background.consume(queue.claim, lease=Lease(renew, ttl_seconds=0.6))
    async def build(item: str) -> None:
        await retried.wait()

    app = Application(background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await queue.changed.wait()
    assert queue.settled == [("report", "done")]


@pytest.mark.parametrize("claim_seconds", [0, 0.8])
async def test_item_is_cancelled_before_the_ttl_of_its_claim_ends(
    claim_seconds: float,
) -> None:
    background = Background()
    loop = asyncio.get_running_loop()
    cancelled = asyncio.Event()
    times: list[float] = []

    async def claim() -> str | None:
        if times:
            return None
        times.append(loop.time())
        returned = asyncio.Event()
        loop.call_later(claim_seconds, returned.set)
        await returned.wait()
        return "stale"

    @background.consume(claim, lease=Lease(_unreachable, ttl_seconds=1.2))
    async def build(item: str) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            times.append(loop.time())
            cancelled.set()

    app = Application(background=[background]).build(FastAPI())
    async with asyncio.timeout(5), app.router.lifespan_context(app):
        await cancelled.wait()
    claimed_at, cancelled_at = times
    assert cancelled_at - claimed_at < 1.2


async def test_claim_that_waits_longer_than_the_ttl_is_renewed_at_once() -> None:
    background = Background()
    renewed, finished = asyncio.Event(), asyncio.Event()
    claims: list[str] = []

    async def claim() -> str | None:
        if claims:
            return None
        claims.append("late")
        arrived = asyncio.Event()
        asyncio.get_running_loop().call_later(0.7, arrived.set)
        await arrived.wait()
        return "late"

    async def renew(item: str) -> bool:
        renewed.set()
        return True

    @background.consume(claim, lease=Lease(renew, ttl_seconds=0.6))
    async def build(item: str) -> None:
        await renewed.wait()
        finished.set()

    app = Application(background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await finished.wait()


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(None, id="swallowed"),
        pytest.param(RuntimeError("claim lost while saving"), id="failed-cleanup"),
    ],
)
async def test_source_sees_a_cancellation_however_the_handler_reacts(
    error: Exception | None, caplog: pytest.LogCaptureFixture
) -> None:
    background = Background()
    queue = Queue("stale")

    async def renew(item: str) -> bool:
        return False

    @background.consume(queue.claim, lease=Lease(renew, ttl_seconds=0.03))
    async def build(item: str) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if error is not None:
                raise error from None

    app = Application(background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await queue.changed.wait()
    assert queue.settled == [("stale", "cancelled")]
    assert str(error or "") in caplog.text


async def test_shutdown_renews_until_the_current_item_is_finished() -> None:
    background = Background()
    queue = Queue("report")
    started, stopping, renewed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def renew(item: str) -> bool:
        if stopping.is_set():
            renewed.set()
        return True

    @background.consume(queue.claim, lease=Lease(renew, ttl_seconds=0.6))
    async def build(item: str) -> None:
        started.set()
        await renewed.wait()

    app = Application(background=[background]).build(FastAPI())
    async with asyncio.timeout(5), app.router.lifespan_context(app):
        await started.wait()
        stopping.set()
    assert queue.settled == [("report", "done")]


async def test_timeout_inside_the_handler_fails_the_item() -> None:
    background = Background()
    queue = Queue("slow", "next")
    finished = asyncio.Event()

    async def renew(item: str) -> bool:
        return True

    @background.consume(queue.claim, lease=Lease(renew, ttl_seconds=30))
    async def build(item: str) -> None:
        if item == "slow":
            async with asyncio.timeout(0):
                await asyncio.Event().wait()
        finished.set()

    app = Application(background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await finished.wait()
    assert queue.settled == [("slow", "failed"), ("next", "done")]


@dataclass(frozen=True, slots=True)
class LeaseSettings:
    ttl_seconds: float | None


async def test_ttl_setting_of_none_turns_the_consumer_off() -> None:
    background = Background()
    ready = asyncio.Event()
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: LeaseSettings(None), provides=LeaseSettings)

    async def claim() -> str:
        pytest.fail("a disabled consumer must not claim")

    async def renew(item: str) -> bool:
        return True

    @background.consume(
        claim, lease=Lease(renew, ttl_seconds=lambda: None), poll_seconds=60
    )
    async def build(item: str) -> None:
        pass

    @background.consume(
        claim, lease=Lease(renew, ttl_seconds=ref(LeaseSettings).ttl_seconds)
    )
    async def publish(item: str) -> None:
        pass

    @background.listener()
    async def listen() -> None:
        ready.set()

    feature = Feature(name="reports", providers=[provider])
    app = Application(features=[feature], background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await ready.wait()


def test_renewal_dependencies_are_checked_before_startup() -> None:
    background = Background()

    async def claim() -> str | None:
        return None

    async def renew(item: str, queue: Inject[Queue]) -> bool:
        return True

    @background.consume(claim, lease=Lease(renew, ttl_seconds=30))
    async def build(item: str) -> None:
        pass

    with pytest.raises(FeatureConfigurationError, match=r"lease .*renew.*Queue"):
        Application(background=[background]).build(FastAPI())


@pytest.mark.parametrize("seconds", [0, -1, float("nan"), float("inf"), True])
def test_ttl_must_be_finite_and_positive(seconds: float) -> None:
    async def claim() -> str | None:
        return None

    async def renew(item: str) -> bool:
        return True

    async def build(item: str) -> None:
        pass

    register = Background().consume(claim, lease=Lease(renew, ttl_seconds=seconds))
    with pytest.raises(ConfigurationError, match="ttl_seconds"):
        register(build)


@pytest.mark.parametrize("late", [False, True])
async def test_refused_claim_is_never_acknowledged(*, late: bool) -> None:
    jobs = Background()
    queue = Queue("report")
    refused = asyncio.Event()
    started: list[str] = []

    async def claim() -> AsyncIterator[str | None]:
        if late:
            arrived = asyncio.Event()
            asyncio.get_running_loop().call_later(0.2, arrived.set)
            await arrived.wait()
        async with asynccontextmanager(queue.claim)() as item:
            yield item

    async def renew(item: str) -> bool:
        refused.set()
        return False

    @jobs.consume(claim, lease=Lease(renew, ttl_seconds=0.12))
    async def consume(item: str) -> None:
        started.append(item)
        if not late:
            await refused.wait()

    app = Application(background=[jobs]).build()
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await queue.changed.wait()
    assert refused.is_set()
    assert started == ([] if late else ["report"])
    assert queue.settled == [("report", "cancelled")]
