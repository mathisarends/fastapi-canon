import asyncio
import json
from collections.abc import Callable

import pytest
from fastapi import FastAPI

from fastapi_canon import Application, Background
from fastapi_canon.integrations import JobLogging, Logging


async def test_job_filter_distinguishes_handlers_with_the_same_name(
    capsys: pytest.CaptureFixture[str],
) -> None:
    jobs = Background()
    first, second = asyncio.Event(), asyncio.Event()

    def register(ready: asyncio.Event) -> Callable[..., object]:
        @jobs.every(seconds=60)
        async def poll() -> None:
            ready.set()

        return poll

    excluded = register(first)
    register(second)
    logs = Logging(jobs=JobLogging(exclude_success=[excluded]))
    app = Application(service="jobs", background=[jobs], logging=logs).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await first.wait()
        await second.wait()
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [item["event"] for item in records if "job_id" in item] == ["job.completed"]


async def test_job_exclusions_keep_slow_runs_failures_and_cancellations(
    capsys: pytest.CaptureFixture[str],
) -> None:
    jobs = Background()
    slow, failed, waiting = asyncio.Event(), asyncio.Event(), asyncio.Event()

    @jobs.every(seconds=60)
    async def poll() -> None:
        async with asyncio.TaskGroup() as group:
            group.create_task(failed.wait())
            group.create_task(waiting.wait())
        slow.set()

    @jobs.every(seconds=60)
    async def broken() -> None:
        failed.set()
        raise RuntimeError("failed")

    @jobs.listener()
    async def listen() -> None:
        waiting.set()
        await asyncio.Event().wait()

    logs = Logging(
        jobs=JobLogging(exclude_success=[poll, broken, listen], slow_ms=0.000001)
    )
    app = Application(service="jobs", background=[jobs], logging=logs).build(FastAPI())
    async with asyncio.timeout(3), app.router.lifespan_context(app):
        await slow.wait()
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    events = {item["event"]: item["level"] for item in records if "job_id" in item}
    assert events["job.completed"] == "warning"
    assert events["job.failed"] == "error"
    assert "job.cancelled" in events


def test_job_logging_references_must_be_registered() -> None:
    async def unused() -> None:
        pass

    logs = Logging(jobs=JobLogging(exclude_success=[unused]))
    report = Application(service="jobs", logging=logs).check(FastAPI())
    assert any(
        issue.code == "canon.logging.E001" and "unused" in issue.message
        for issue in report.issues
    )
