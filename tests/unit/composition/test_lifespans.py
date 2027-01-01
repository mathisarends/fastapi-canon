from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from dishka import Provider, Scope, provide
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_canon import Application, Feature, Inject
from fastapi_canon.errors import FeatureConfigurationError


class Worker:
    def __init__(self) -> None:
        self.events: list[str] = []


class WorkerProvider(Provider):
    worker = provide(Worker, scope=Scope.APP)


class RequestWorkerProvider(Provider):
    worker = provide(Worker, scope=Scope.REQUEST)


@asynccontextmanager
async def worker_lifespan(app: FastAPI, worker: Inject[Worker]) -> AsyncIterator[None]:
    app.state.worker = worker
    worker.events.append("start")
    try:
        yield
    finally:
        worker.events.append("stop")


def test_lifespan_receives_injected_app_services_and_the_application() -> None:
    app = Application(
        features=(
            Feature(
                name="workers", providers=[WorkerProvider], lifespan=worker_lifespan
            ),
        )
    ).build(FastAPI())

    with TestClient(app):
        worker = app.state.worker
        assert worker.events == ["start"]

    assert worker.events == ["start", "stop"]


async def test_lifespan_list_shares_services_and_unwinds_in_reverse() -> None:
    async def check(worker: Inject[Worker]) -> None:
        worker.events.append("check")

    async def register(worker: Inject[Worker]) -> AsyncIterator[dict[str, Worker]]:
        worker.events.append("register")
        try:
            yield {"worker": worker}
        finally:
            worker.events.append("unregister")

    feature = Feature(
        name="workers",
        providers=[WorkerProvider],
        lifespan=[check, worker_lifespan, register],
    )
    app = Application(features=[feature]).build(FastAPI())

    async with app.router.lifespan_context(app) as state:
        worker = app.state.worker
        assert state == {"worker": worker}
        assert worker.events == ["check", "start", "register"]
    assert worker.events == ["check", "start", "register", "unregister", "stop"]


def test_single_startup_function_receives_the_application() -> None:
    async def ready(app: FastAPI) -> None:
        app.state.ready = True

    app = Application(features=[Feature(name="api", lifespan=ready)]).build(FastAPI())
    with TestClient(app):
        assert app.state.ready is True


def test_lifespan_rejects_non_callable_list_items() -> None:
    hooks: list[Any] = [worker_lifespan, None]
    with pytest.raises(FeatureConfigurationError, match=r"workers.*lifespan\[1\]"):
        Feature(name="workers", lifespan=hooks)


def test_lifespan_service_without_app_scope_binding_fails_preflight() -> None:
    async def ready() -> None:
        pytest.fail("Checks must not start lifespans")

    composition = Application(
        features=(
            Feature(
                name="workers",
                providers=[RequestWorkerProvider],
                lifespan=[ready, worker_lifespan],
            ),
        )
    )

    report = composition.check(FastAPI())

    assert any(
        check.name == "providers.lifespan:workers[1]" and check.status == "failed"
        for check in report.checks
    )
    issue = next(
        issue for issue in report.issues if issue.code == "canon.providers.E005"
    )
    assert issue.feature_names == ("workers",)
    assert issue.locations[-1].endswith(".Worker")
    with pytest.raises(FeatureConfigurationError, match=r"canon\.providers\.E005"):
        composition.build(FastAPI())


def test_lifespan_rejects_parameters_that_are_neither_app_nor_injected() -> None:
    @asynccontextmanager
    async def ambiguous(
        app: FastAPI, name: str, worker: Inject[Worker]
    ) -> AsyncIterator[None]:
        del app, name, worker
        yield

    with pytest.raises(FeatureConfigurationError, match="app, name are neither"):
        Feature(name="workers", lifespan=ambiguous)
