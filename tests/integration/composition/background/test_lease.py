import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest
from dishka import Provider, Scope
from fastapi import FastAPI

from fastapi_canon import Background, Composition, Feature, Inject, Lease
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.integrations import Logging


class Queue:
    def __init__(self, *items: str) -> None:
        self._items = list(items)
        self.settled: list[tuple[str, str]] = []

    async def claim(self) -> AsyncIterator[str | None]:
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
    app = Composition(features=[feature], background=[background]).build(FastAPI())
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

    app = Composition(
        service="reports", background=[background], logging=Logging()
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
        pytest.param(_hanging, "", id="hanging"),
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

    app = Composition(background=[background]).build(FastAPI())
    with caplog.at_level(logging.WARNING):
        async with asyncio.timeout(3), app.router.lifespan_context(app):
            await cancelled.wait()
    assert queue.settled == [("stale", "cancelled")]
    assert "lease expired after 0.09 seconds" in caplog.text
    assert expected in caplog.text


async def test_handler_that_swallows_the_cancellation_is_not_acknowledged() -> None:
    background = Background()
    queue = Queue("stale")
    swallowed = asyncio.Event()

    async def renew(item: str) -> bool:
        return False

    @background.consume(queue.claim, lease=Lease(renew, ttl_seconds=0.03))
    async def build(item: str) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            swallowed.set()

    app = Composition(background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await swallowed.wait()
    assert queue.settled == [("stale", "cancelled")]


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

    app = Composition(background=[background]).build(FastAPI())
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

    app = Composition(background=[background]).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await finished.wait()
    assert queue.settled == [("slow", "failed"), ("next", "done")]


@dataclass(frozen=True, slots=True)
class LeaseSettings:
    ttl_seconds: float | None


async def test_ttl_setting_of_none_turns_the_consumer_off() -> None:
    background = Background(settings=LeaseSettings)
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
        claim, lease=Lease(renew, ttl_seconds=background.settings.ttl_seconds)
    )
    async def publish(item: str) -> None:
        pass

    @background.listener()
    async def listen() -> None:
        ready.set()

    feature = Feature(name="reports", providers=[provider])
    app = Composition(features=[feature], background=[background]).build(FastAPI())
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
        Composition(background=[background]).build(FastAPI())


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
