import asyncio
import json
import signal
import subprocess
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from http.client import HTTPConnection
from pathlib import Path
from textwrap import dedent
from threading import Timer
from typing import NewType

import pytest
from dishka import Provider, Scope, provide
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from fastapi_canon import (
    Background,
    Bundle,
    Composition,
    Error,
    Feature,
    Inject,
    Router,
    Service,
    WebSocket,
    authenticated,
    check_app,
    inspect_app,
)
from fastapi_canon.cli import main
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integrations import Logging, Mcp, Peer, RequestLogging

Owner = NewType("Owner", str)


class TaskMissing(Exception):
    pass


class LoginRequired(Exception):
    pass


class Account:
    pass


@authenticated(denied=Error(error=LoginRequired, status=401, code="login_required"))
def signed_in() -> Account:
    return Account()


class OwnerProvider(Provider):
    @provide(scope=Scope.REQUEST)
    def owner(self, account: Account) -> Owner:
        return Owner("ada")


def recording_job(started: list[str], name: str) -> Background:
    background = Background()

    @background.every(seconds=60)
    async def run() -> None:
        started.append(name)

    return background


async def _settled(app: FastAPI) -> None:
    async with asyncio.timeout(5), app.router.lifespan_context(app):
        for _ in range(10):
            await asyncio.sleep(0)


async def test_each_process_starts_only_its_groups() -> None:
    started: list[str] = []
    capacity, reaper, runner = (
        recording_job(started, name) for name in ("capacity", "reaper", "runner")
    )
    composition = Composition(
        features=[
            Feature(name="capacity", jobs=[capacity]),
            Feature(name="runs", jobs=[reaper, runner]),
        ]
    )
    scheduler = composition.worker("scheduler", jobs=[reaper, capacity])
    expected = [
        (composition.build(FastAPI()), ["capacity", "reaper", "runner"]),
        (composition.build(FastAPI(), jobs=[capacity]), ["capacity"]),
        (composition.build(FastAPI(), jobs=False), []),
        (scheduler.build(FastAPI()), ["capacity", "reaper"]),
        (scheduler.build(FastAPI(), jobs=False), []),
    ]
    for app, names in expected:
        started.clear()
        await _settled(app)
        assert started == names


def test_worker_mounts_no_feature_routes_and_keeps_the_error_catalog() -> None:
    entered: list[str] = []

    @asynccontextmanager
    async def router_lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        entered.append("router")
        yield

    @asynccontextmanager
    async def feature_lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        entered.append("feature")
        yield

    missing = Error(error=TaskMissing, status=404, code="task_missing")
    tasks = Router(namespace="tasks", prefix="/tasks", lifespan=router_lifespan)

    @tasks.get("/{task_id}", raises=[missing])
    async def get(task_id: int) -> int:
        return task_id

    @tasks.ws.method()
    async def watch() -> int:
        return 1

    @tasks.mcp.tool()
    async def find() -> int:
        return 1

    @tasks.webrtc("/video")
    async def video() -> AsyncIterator[Peer]:
        raise NotImplementedError
        yield

    composition = Composition(
        service=Service(name="api", version="1.4.2"),
        prefix="/api",
        bundles=[
            Bundle(
                name="core",
                features=[
                    Feature(name="tasks", routers=[tasks], lifespan=feature_lifespan)
                ],
            )
        ],
        websocket=WebSocket("/ws"),
        mcp=Mcp(),
    )
    source = inspect_app(composition.build(FastAPI()))
    assert source.operations and source.websockets and source.mcp_endpoints

    probes = APIRouter()

    @probes.get("/probe")
    async def probe() -> None:
        raise TaskMissing

    app = FastAPI()
    app.include_router(probes)
    composition.worker("scheduler", jobs=[]).build(app)
    assert app.openapi()["paths"].keys() == {"/probe"}
    description = inspect_app(app)
    assert description.service == Service(name="scheduler", version="1.4.2")
    assert {operation.path for operation in description.operations} <= {"/probe"}
    assert description.websockets == description.mcp_endpoints == ()
    (tasks_feature,) = (f for f in description.features if f.name == "tasks")
    assert tasks_feature.websocket_operations == tasks_feature.mcp_operations == ()

    with TestClient(app) as client:
        assert entered == ["feature"]
        assert client.get("/api/tasks/1").status_code == 404
        response = client.get("/probe")
    assert response.status_code == 404
    assert response.json()["code"] == "task_missing"


def test_worker_probe_injects_a_service_and_declares_a_feature_error() -> None:
    class NotReady(Exception):
        pass

    class Broker:
        async def ping(self) -> None:
            raise NotReady

    not_ready = Error(error=NotReady, status=503, code="service_not_ready")
    provider = Provider(scope=Scope.APP)
    provider.provide(Broker)
    health = Router(namespace="health")

    @health.get("/ready", raises=[not_ready])
    async def ready(broker: Inject[Broker]) -> None:
        await broker.ping()

    composition = Composition(
        features=[Feature(name="broker", providers=[provider], raises=[not_ready])]
    )
    app = FastAPI()
    app.include_router(health)
    composition.worker("scheduler", jobs=[]).build(app)

    report = check_app(app)
    assert report.complete and not report.issues
    assert "503" in app.openapi()["paths"]["/ready"]["get"]["responses"]
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["code"] == "service_not_ready"


def test_worker_replaces_the_service_and_logs_under_its_name(
    capsys: pytest.CaptureFixture[str],
) -> None:
    logs = Logging(requests=RequestLogging(exclude_success=["/tasks"]))
    router = Router()

    @router.get("/tasks")
    async def tasks() -> list[str]:
        return []

    composition = Composition(
        service="api", logging=logs, features=[Feature(name="tasks", routers=[router])]
    )
    app = FastAPI()

    @app.get("/probe")
    async def probe() -> str:
        return "ok"

    composition.worker(Service(name="scheduler"), jobs=[]).build(app)
    assert app.openapi()["paths"].keys() == {"/probe"}
    assert {operation.path for operation in inspect_app(app).operations} <= {"/probe"}
    assert check_app(app).issues == ()
    with TestClient(app) as client:
        client.get("/probe")
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert {record["service"] for record in records} == {"scheduler"}


@pytest.mark.parametrize("root", [False, True])
def test_worker_accepts_providers_that_build_on_a_gate_value(root: bool) -> None:
    router = Router(requires=() if root else signed_in)

    @router.get("/me")
    async def me(owner: Inject[Owner]) -> str:
        return owner

    composition = Composition(
        features=[
            Feature(name="accounts", routers=[router], providers=[OwnerProvider])
        ],
        router_factory=lambda: Router(requires=signed_in if root else ()),
    )
    worker = composition.worker("scheduler", jobs=[])
    assert not worker.check(FastAPI()).has_errors
    worker.override(signed_in.returning(Account())).build(FastAPI())


def test_worker_checks_the_dependencies_of_its_own_jobs() -> None:
    started: list[str] = []
    valid = recording_job(started, "valid")
    invalid = Background()

    @invalid.task()
    async def listen(missing: Inject[float]) -> None:
        pass

    composition = Composition(features=[Feature(name="runs", jobs=[valid, invalid])])
    assert composition.check(FastAPI()).has_errors
    assert not composition.worker("one", jobs=[valid]).check(FastAPI()).has_errors
    (issue,) = composition.worker("two", jobs=[invalid]).check(FastAPI()).issues
    assert "listen" in issue.message


def test_undeclared_groups_are_rejected_by_name() -> None:
    declared, stray = Background(), Background()

    @declared.task()
    async def listen() -> None:
        pass

    @stray.task()
    async def sweep_runs() -> None:
        pass

    composition = Composition(features=[Feature(name="runs", jobs=[declared])])
    with pytest.raises(ConfigurationError, match=r"jobs\[1\].*sweep_runs.*no feature"):
        composition.worker("scheduler", jobs=[declared, stray])
    with pytest.raises(ConfigurationError, match=r"jobs\[0\].*sweep_runs.*no feature"):
        composition.build(FastAPI(), jobs=[stray])
    worker = composition.worker("scheduler", jobs=[])
    with pytest.raises(ConfigurationError, match=r"listen.*leaves out"):
        worker.build(FastAPI(), jobs=[declared])


@pytest.mark.parametrize(
    "jobs",
    [
        pytest.param(None, id="none"),
        pytest.param(Background(), id="bare-group"),
        pytest.param(["reaper"], id="name"),
    ],
)
def test_jobs_must_be_a_sequence_of_groups(jobs: object) -> None:
    composition = Composition()
    with pytest.raises(ConfigurationError, match="Background"):
        composition.build(FastAPI(), jobs=jobs)  # type: ignore[arg-type]  # invalid input under test


async def test_worker_combines_with_for_test_and_override_in_both_orders() -> None:
    results: list[str] = []
    runner, reports = Background(), Background()

    @runner.every(seconds=60)
    async def run(name: Inject[str]) -> None:
        results.append(name)

    @reports.every(seconds=60)
    async def report() -> None:
        results.append("report")

    original = Provider(scope=Scope.APP)
    original.provide(lambda: "original", provides=str)
    fake = Provider(scope=Scope.APP)
    fake.provide(lambda: "fake", provides=str)
    composition = Composition(
        features=[
            Feature(name="runs", providers=[original], jobs=[runner]),
            Feature(name="reports", jobs=[reports]),
        ]
    )
    before = composition.for_test(features=["runs"]).override(fake)
    after = composition.worker("worker", jobs=[runner, reports])
    for derived in (
        before.worker("worker", jobs=[runner]),
        after.for_test(features=["runs"]).override(fake),
        after.override(fake).for_test(features=["runs"]),
    ):
        results.clear()
        app = derived.build(FastAPI())
        assert inspect_app(app).service == Service(name="worker")
        await _settled(app)
        assert results == ["fake"]
    with pytest.raises(ConfigurationError, match=r"report.*leaves out.*for_test"):
        before.worker("worker", jobs=[reports])


def test_worker_cannot_enable_mcp_for_a_test() -> None:
    worker = Composition(features=[Feature(name="runs")]).worker("worker", jobs=[])
    with pytest.raises(ConfigurationError, match="MCP"):
        worker.for_test(features=["runs"], mcp=Mcp())


def test_failed_listener_stops_the_process_after_an_orderly_shutdown() -> None:
    history: list[str] = []
    background = Background()
    running, stopping, flushing = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Services(Provider):
        @provide(scope=Scope.APP)
        async def service(self) -> AsyncGenerator[str]:
            yield "service"
            await asyncio.sleep(0)
            history.append("service closed")

    async def flush() -> None:
        await flushing.wait()
        await asyncio.sleep(0)
        history.append("flushed")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        task = asyncio.create_task(flush())
        yield
        flushing.set()
        await task
        history.append("feature stopped")

    @background.every(seconds=60)
    async def deliver() -> None:
        running.set()
        await stopping.wait()
        history.append("delivery finished")

    @background.task()
    async def sibling() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            history.append("sibling stopped")
            stopping.set()

    @background.task()
    async def listen(service: Inject[str]) -> None:
        await running.wait()
        raise RuntimeError("disconnected")

    feature = Feature(
        name="runs", providers=[Services], jobs=[background], lifespan=lifespan
    )
    composition = Composition(features=[feature])
    app = composition.worker("worker", jobs=[background]).build(FastAPI())

    async def serve() -> None:
        async with asyncio.timeout(5):
            async with app.router.lifespan_context(app):
                await asyncio.Event().wait()
            await asyncio.sleep(0)
            history.append("application stopped")

    with pytest.raises(SystemExit) as stopped:
        asyncio.run(serve())
    assert stopped.value.code == 1
    assert history == [
        "sibling stopped",
        "delivery finished",
        "flushed",
        "feature stopped",
        "service closed",
        "application stopped",
    ]


_WORKER_MODULE = dedent(
    """
    from contextlib import asynccontextmanager

    from dishka import Provider, Scope
    from fastapi import FastAPI

    from fastapi_canon import Background, Composition, Feature, Inject

    listeners, broken = Background(), Background()


    async def connection():
        yield "connected"
        print("service closed", flush=True)


    services = Provider(scope=Scope.APP)
    services.provide(connection, provides=str)


    @listeners.task()
    async def listen(connection: Inject[str]) -> None:
        raise RuntimeError("broker disconnected")


    @broken.task()
    async def unresolvable(value: Inject[float]) -> None:
        pass


    @asynccontextmanager
    async def lifespan(_app):
        yield
        print("feature stopped", flush=True)


    composition = Composition(
        features=[
            Feature(
                name="runs",
                providers=[services],
                jobs=[listeners, broken],
                lifespan=lifespan,
            )
        ]
    )
    worker = composition.worker("worker", jobs=[listeners])
    app = worker.build(FastAPI())
    """
)


def test_failed_listener_ends_uvicorn_with_a_nonzero_exit_code(tmp_path: Path) -> None:
    (tmp_path / "failing_worker.py").write_text(_WORKER_MODULE, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "uvicorn", "failing_worker:app", "--port", "0"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 1
    assert "listen failed and stops the worker" in result.stderr
    assert "broker disconnected" in result.stderr
    assert result.stdout.splitlines() == ["feature stopped", "service closed"]


_BUSY_WORKER_MODULE = dedent(
    """
    import asyncio

    from fastapi import FastAPI

    from fastapi_canon import Background, Composition, Feature

    jobs = Background()
    stopping = asyncio.Event()


    @jobs.task()
    async def listen() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            stopping.set()


    @jobs.every(seconds=60)
    async def deliver() -> None:
        print("delivery started", flush=True)
        try:
            await stopping.wait()
            print("delivery finished", flush=True)
        finally:
            print("delivery released", flush=True)


    composition = Composition(features=[Feature(name="runs", jobs=[jobs])])
    app = composition.worker("worker", jobs=[jobs]).build(FastAPI())
    """
)


@contextmanager
def running_uvicorn(
    target: str, directory: Path, *, seconds: float = 60
) -> Iterator[subprocess.Popen[str]]:
    with subprocess.Popen(
        [sys.executable, "-m", "uvicorn", target, "--port", "0"],
        cwd=directory,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    ) as process:
        watchdog = Timer(seconds, process.kill)
        watchdog.start()
        try:
            yield process
        finally:
            watchdog.cancel()
            process.kill()


def output_until(process: subprocess.Popen[str], marker: str) -> str:
    assert process.stdout is not None
    output = ""
    for line in process.stdout:
        output += line
        if marker in line:
            return line
    pytest.fail(f"uvicorn ended before it printed {marker!r}:\n{output}")


def test_a_stalled_startup_fails_instead_of_hanging(tmp_path: Path) -> None:
    (tmp_path / "stalled.py").write_text("import time\ntime.sleep(60)\n", "utf-8")
    with (
        running_uvicorn("stalled:app", tmp_path, seconds=2) as process,
        pytest.raises(pytest.fail.Exception, match="before it printed 'started'"),
    ):
        output_until(process, "started")


_PROBED_WORKER_MODULE = dedent(
    """
    import asyncio
    from contextlib import asynccontextmanager

    from fastapi import FastAPI

    from fastapi_canon import Background, Composition, Feature

    listeners = Background()
    probing, stopping = asyncio.Event(), asyncio.Event()


    @listeners.task()
    async def listen() -> None:
        await probing.wait()
        raise RuntimeError("broker disconnected")


    async def flush() -> None:
        await stopping.wait()
        await asyncio.sleep(0.01)
        print("step: flushed", flush=True)


    @asynccontextmanager
    async def feature_lifespan(_app):
        task = asyncio.create_task(flush())
        yield
        stopping.set()
        await task
        print("step: feature stopped", flush=True)


    @asynccontextmanager
    async def app_lifespan(_app):
        yield
        await asyncio.sleep(0.01)
        print("step: application stopped", flush=True)


    app = FastAPI(lifespan=app_lifespan)


    @app.get("/probe")
    async def probe() -> str:
        probing.set()
        await asyncio.sleep(0.5)
        print("step: probe finished", flush=True)
        return "ok"


    feature = Feature(name="runs", jobs=[listeners], lifespan=feature_lifespan)
    composition = Composition(features=[feature])
    composition.worker("worker", jobs=[listeners]).build(app)
    """
)


def test_failed_listener_finishes_requests_and_feature_tasks(tmp_path: Path) -> None:
    (tmp_path / "probed_worker.py").write_text(_PROBED_WORKER_MODULE, encoding="utf-8")
    with running_uvicorn("probed_worker:app", tmp_path) as process:
        address = output_until(process, "running on").split("http://")[1].split()[0]
        connection = HTTPConnection(address, timeout=30)
        connection.request("GET", "/probe")
        response = connection.getresponse()
        assert (response.status, response.read()) == (200, b'"ok"')
        output, _ = process.communicate()
    steps = [line for line in output.splitlines() if line.startswith("step: ")]
    assert steps == [
        "step: probe finished",
        "step: flushed",
        "step: feature stopped",
        "step: application stopped",
    ]
    assert process.returncode == 1


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows ends a process on SIGTERM immediately"
)
def test_sigterm_lets_a_running_job_finish(tmp_path: Path) -> None:
    (tmp_path / "busy_worker.py").write_text(_BUSY_WORKER_MODULE, encoding="utf-8")
    with running_uvicorn("busy_worker:app", tmp_path) as process:
        output_until(process, "delivery started")
        process.terminate()
        output, _ = process.communicate()
    steps = [line for line in output.splitlines() if line.startswith("delivery")]
    assert steps == ["delivery finished", "delivery released"]
    assert process.returncode == -signal.SIGTERM


def test_cli_checks_and_inspects_a_worker_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "checked_worker.py").write_text(_WORKER_MODULE, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(tmp_path)
    app = ["--app", "checked_worker:app"]
    assert main(["check", "composition", *app, "--require-complete"]) == 0
    target = ["--composition", "checked_worker:composition"]
    assert main(["check", "composition", *target]) == 1
    capsys.readouterr()
    assert main(["inspect", *app, "--format", "json"]) == 0
    snapshot = json.loads(capsys.readouterr().out)
    assert snapshot["service"]["name"] == "worker"
    assert [feature["name"] for feature in snapshot["features"]] == ["runs"]
