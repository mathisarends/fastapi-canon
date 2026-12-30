import asyncio
from dataclasses import dataclass

import pytest
from dishka import Provider, Scope
from fastapi import FastAPI

from fastapi_canon import Background, Composition, Feature, Inject, Worker, ref
from fastapi_canon.errors import FeatureConfigurationError


@dataclass(frozen=True, slots=True)
class JobSettings:
    concurrency: int
    poll: float
    refresh: float | None
    grace: float


options = ref(JobSettings)


def job_settings(settings: JobSettings, scope: Scope = Scope.APP) -> Provider:
    provider = Provider(scope=scope)
    provider.provide(lambda: settings, provides=JobSettings)
    return provider


async def test_settings_fields_resolve_per_runtime_after_overrides() -> None:
    jobs = Background()
    calls: list[int] = []
    started = asyncio.Event()
    release = asyncio.Event()
    refreshed = asyncio.Event()

    async def claim() -> int:
        return len(calls)

    @jobs.consume(claim, concurrency=options.concurrency, poll_seconds=options.poll)
    async def execute(item: int, settings: Inject[JobSettings]) -> None:
        calls.append(item)
        if len(calls) == settings.concurrency:
            started.set()
        await release.wait()

    @jobs.every(seconds=options.refresh)
    async def refresh() -> None:
        refreshed.set()

    feature = Feature(name="jobs", providers=[job_settings(JobSettings(1, 1, None, 0))])
    worker = Worker("runner", background=[jobs], grace_seconds=options.grace)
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
    jobs = Background()

    @jobs.every(seconds=options.refresh)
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
    jobs = Background()

    async def claim() -> int:
        pytest.fail("options must be validated before claiming")

    @jobs.consume(claim, concurrency=options.concurrency, poll_seconds=options.poll)
    async def do_work(item: int) -> None:
        pass

    worker = Worker("runner", background=[jobs], grace_seconds=options.grace)
    feature = Feature(name="jobs", providers=[job_settings(setting)])
    app = Composition(features=[feature], workers=[worker]).worker("runner")
    with pytest.raises(FeatureConfigurationError, match=expected) as failure:
        async with app.router.lifespan_context(app):
            pytest.fail("invalid options should fail startup")
    assert "4321" not in str(failure.value)


def test_settings_are_not_constructed_for_checks_or_contract_export() -> None:
    jobs = Background()

    @jobs.every(seconds=options.refresh)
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


@dataclass(frozen=True, slots=True)
class QueueSettings:
    capacity: int


async def test_consumer_combines_fields_from_two_async_app_providers() -> None:
    jobs = Background()
    calls: list[str] = []
    ready = asyncio.Event()

    async def load_jobs() -> JobSettings:
        calls.append("jobs")
        return JobSettings(1, 60, None, 0)

    async def load_queue() -> QueueSettings:
        calls.append("queue")
        return QueueSettings(2)

    async def claim() -> None:
        ready.set()

    @jobs.consume(
        claim, concurrency=ref(QueueSettings).capacity, poll_seconds=options.poll
    )
    async def execute(item: object) -> None:
        pytest.fail("no items available")

    provider = Provider(scope=Scope.APP)
    provider.provide(load_jobs)
    provider.provide(load_queue)
    feature = Feature(name="jobs", providers=[provider])
    app = Composition(features=[feature], background=[jobs]).build(FastAPI())
    assert not calls
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await ready.wait()
    assert sorted(calls) == ["jobs", "queue"]
