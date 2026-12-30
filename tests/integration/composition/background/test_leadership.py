import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import pytest
from dishka import Provider, Scope

from fastapi_canon import (
    Background,
    Feature,
    Inject,
    Lost,
    Shutdown,
    Worker,
)
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.testing import running


@dataclass(frozen=True, slots=True)
class Node:
    name: str
    grace_seconds: float


class Election:
    def __init__(self) -> None:
        self.history: list[str] = []
        self.acquired = asyncio.Event()
        self.released = asyncio.Event()
        self.lost = asyncio.Event()
        self.failures = 0

    @asynccontextmanager
    async def lock(self, node: Inject[Node]) -> AsyncIterator[Lost]:
        if self.failures:
            self.failures -= 1
            self.history.append("refused")
            raise ConnectionError("database unavailable")
        self.history.append(f"acquired by {node.name}")
        self.acquired.set()
        try:
            yield self.lost.wait
        finally:
            self.history.append("released")
            self.released.set()


def node_provider(grace_seconds: float = 5) -> Provider:
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: Node("node-1", grace_seconds), provides=Node)
    return provider


def scheduler(election: Election) -> Worker:
    background = Background()

    @background.listener()
    async def listen() -> None:
        election.history.append("listener started")
        try:
            await asyncio.Event().wait()
        finally:
            election.history.append("listener stopped")

    return Worker(
        "scheduler",
        features=[Feature(name="runs", providers=[node_provider()])],
        background=[background],
        leadership=election.lock,
    )


async def test_groups_run_only_while_the_worker_leads() -> None:
    election = Election()
    async with asyncio.timeout(10), running(scheduler(election)):
        await election.acquired.wait()
        election.acquired.clear()
        election.lost.set()
        await election.released.wait()
        election.lost.clear()
        election.released.clear()
        await election.acquired.wait()
    term = ["acquired by node-1", "listener started", "listener stopped", "released"]
    assert election.history == term * 2


async def test_invalid_job_settings_fail_startup_before_election() -> None:
    election = Election()
    jobs = Background(settings=Node)

    @jobs.every(seconds=jobs.settings.grace_seconds)
    async def poll() -> None:
        pytest.fail("invalid options must prevent execution")

    worker = Worker(
        "leader",
        features=[Feature(name="nodes", providers=[node_provider(-1)])],
        background=[jobs],
        leadership=election.lock,
    )
    with pytest.raises(ConfigurationError, match=r"poll seconds.*Node.grace_seconds"):
        async with running(worker):
            pytest.fail("invalid job settings must fail startup")
    assert election.history == []


async def test_a_refused_election_is_retried() -> None:
    election = Election()
    election.failures = 1
    async with asyncio.timeout(10), running(scheduler(election)):
        await election.acquired.wait()
    assert election.history[:2] == ["refused", "acquired by node-1"]


async def test_shutdown_ends_a_pending_election() -> None:
    waiting, cancelled = asyncio.Event(), asyncio.Event()
    started: list[str] = []
    background = Background()

    @background.every(seconds=60)
    async def reap() -> None:
        started.append("reap")

    @asynccontextmanager
    async def lock() -> AsyncIterator[Lost]:
        waiting.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        yield asyncio.Event().wait

    worker = Worker("scheduler", background=[background], leadership=lock)
    async with asyncio.timeout(5), running(worker):
        await waiting.wait()
    assert cancelled.is_set()
    assert started == []


async def test_the_check_names_a_leadership_without_its_service() -> None:
    @asynccontextmanager
    async def lock(node: Inject[Node]) -> AsyncIterator[Lost]:
        yield asyncio.Event().wait

    worker = Worker("scheduler", leadership=lock)
    (issue,) = worker.check().issues
    assert issue.message.startswith("Leadership ")
    assert "lock cannot resolve" in issue.message
    with pytest.raises(ConfigurationError, match=r"Leadership .*lock cannot resolve"):
        async with running(worker):
            pytest.fail("a missing service must fail startup")


@pytest.mark.parametrize(
    ("grace_seconds", "finished"),
    [pytest.param(5, True, id="waits"), pytest.param(0, False, id="cancels")],
)
async def test_grace_seconds_reads_a_service(
    grace_seconds: float, finished: bool
) -> None:
    delivering, stopping = asyncio.Event(), asyncio.Event()
    history: list[str] = []
    background = Background()

    @background.listener()
    async def listen() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            stopping.set()

    @background.every(seconds=60)
    async def deliver() -> None:
        delivering.set()
        await stopping.wait()
        history.append("finished")

    def grace(node: Inject[Node]) -> float:
        return node.grace_seconds

    worker = Worker(
        "runner",
        features=[Feature(name="runs", providers=[node_provider(grace_seconds)])],
        background=[background],
        grace_seconds=grace,
    )
    async with asyncio.timeout(5), running(worker):
        await delivering.wait()
    assert (history == ["finished"]) is finished


@pytest.mark.parametrize(
    ("options", "message"),
    [
        pytest.param({"grace_seconds": -1}, "grace_seconds", id="negative-grace"),
        pytest.param({"leadership": "lock"}, "leadership", id="named-leadership"),
        pytest.param({"routers": [object()]}, "routers", id="foreign-router"),
    ],
)
def test_worker_rejects_invalid_options(
    options: dict[str, object], message: str
) -> None:
    with pytest.raises(ConfigurationError, match=message):
        Worker("scheduler", **options)  # type: ignore[arg-type]  # invalid input under test


async def test_leadership_loss_drains_and_reacquires_with_a_fresh_signal() -> None:
    election = Election()
    jobs = Background()
    started = asyncio.Event()
    signals: list[Shutdown] = []

    @jobs.listener()
    async def listen(shutdown: Inject[Shutdown]) -> None:
        signals.append(shutdown)
        started.set()
        await shutdown.wait()
        election.history.append("drained")

    worker = Worker(
        "leader",
        features=[Feature(name="nodes", providers=[node_provider()])],
        background=[jobs],
        leadership=election.lock,
    )
    async with asyncio.timeout(5), running(worker):
        await started.wait()
        started.clear()
        election.lost.set()
        await election.released.wait()
        election.lost.clear()
        await started.wait()
        assert [signal.requested for signal in signals] == [True, False]
    assert election.history == ["acquired by node-1", "drained", "released"] * 2
