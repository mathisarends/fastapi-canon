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
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_canon import (
    Application,
    Background,
    Error,
    Feature,
    Inject,
    Router,
    Service,
    WebSocket,
    Worker,
    authenticated,
    check_app,
    inspect_app,
)
from fastapi_canon.cli import main
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integrations.logging import Logging
from fastapi_canon.integrations.mcp import Mcp
from fastapi_canon.integrations.webrtc import Peer, WebRTC
from fastapi_canon.testing import running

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


async def _settled(process: FastAPI | Worker) -> None:
    async with asyncio.timeout(5), running(process):
        for _ in range(10):
            await asyncio.sleep(0)


async def test_each_process_starts_only_its_groups() -> None:
    started: list[str] = []
    capacity, reaper, runner = (
        recording_job(started, name) for name in ("capacity", "reaper", "runner")
    )
    application = Application(background=[runner])
    scheduler = Worker("scheduler", background=[reaper, capacity])
    expected = [
        (application.build(), ["runner"]),
        (application.build(background=False), []),
        (scheduler, ["reaper", "capacity"]),
        (scheduler.build(), ["reaper", "capacity"]),
        (Worker("idle"), []),
    ]
    for process, names in expected:
        started.clear()
        await _settled(process)
        assert started == names


def test_worker_without_routers_serves_no_schema_or_docs() -> None:
    with TestClient(Worker("processor").build()) as client:
        for path in ("/openapi.json", "/docs", "/redoc"):
            assert client.get(path).status_code == 404


def test_worker_mounts_no_feature_routes_and_keeps_the_error_catalog() -> None:
    entered: list[str] = []

    @asynccontextmanager
    async def router_lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        entered.append("router")
        yield

    @asynccontextmanager
    async def feature_lifespan() -> AsyncGenerator[None]:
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

    probes = Router()

    @probes.get("/probe", raises=[missing])
    async def probe() -> None:
        raise TaskMissing

    shared = Feature(name="tasks", routers=[tasks], lifespan=feature_lifespan)
    application = Application(
        name="api",
        prefix="/api",
        features=[shared],
        websocket=WebSocket("/ws"),
        integrations=[Mcp(), WebRTC()],
    )
    source = inspect_app(application.build())
    assert source.operations and source.websockets and source.mcp_endpoints

    app = Worker(
        Service(name="scheduler", version="1.4.2"), features=[shared], routers=[probes]
    ).build()
    assert (app.title, app.version) == ("scheduler", "1.4.2")
    assert app.openapi()["paths"].keys() == {"/probe"}
    description = inspect_app(app)
    assert description.service == Service(name="scheduler", version="1.4.2")
    assert {operation.path for operation in description.operations} <= {"/probe"}
    assert description.websockets == description.mcp_endpoints == ()
    (tasks_feature,) = (f for f in description.features if f.name == "tasks")
    assert tasks_feature.websocket_operations == tasks_feature.mcp_operations == ()

    with TestClient(app) as client:
        assert entered == ["feature"]
        assert client.get("/tasks/1").status_code == 404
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

    app = Worker(
        "scheduler",
        features=[Feature(name="broker", providers=[provider], raises=[not_ready])],
        routers=[health],
    ).build()

    report = check_app(app)
    assert report.complete and not report.issues
    assert "503" in app.openapi()["paths"]["/ready"]["get"]["responses"]
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["code"] == "service_not_ready"


def test_worker_logs_under_its_name(capsys: pytest.CaptureFixture[str]) -> None:
    probes = Router()

    @probes.get("/probe")
    async def probe() -> str:
        return "ok"

    app = Worker("scheduler", integrations=[Logging()], routers=[probes]).build()
    assert check_app(app).issues == ()
    with TestClient(app) as client:
        client.get("/probe")
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert {record["service"] for record in records} == {"scheduler"}


async def test_worker_accepts_providers_that_build_on_a_gate_value() -> None:
    router = Router(requires=signed_in)

    @router.get("/me")
    async def me(owner: Inject[Owner]) -> str:
        return owner

    accounts = Feature(name="accounts", routers=[router], providers=[OwnerProvider])
    worker = Worker("scheduler", features=[accounts])
    assert not worker.check().has_errors
    for derived in (worker, worker.override(signed_in.returning(Account()))):
        async with running(derived) as services, services.request(Account()) as scope:
            assert await scope.get(Owner) == "ada"


def test_check_covers_the_probes_of_a_worker() -> None:
    class Broker:
        pass

    health = Router(namespace="health")

    @health.get("/ready")
    async def ready(broker: Inject[Broker]) -> None:
        pass

    worker = Worker("runner", routers=[health])
    (issue,) = worker.check().issues
    assert "Broker" in issue.message
    with pytest.raises(ConfigurationError, match="Broker"):
        worker.build()


async def test_worker_checks_the_dependencies_of_its_jobs() -> None:
    jobs = Background()

    @jobs.listener()
    async def listen(missing: Inject[float]) -> None:
        pass

    worker = Worker("runner", background=[jobs])
    (issue,) = worker.check().issues
    assert "listen" in issue.message and "float" in issue.message
    with pytest.raises(ConfigurationError, match="listen"):
        worker.build()
    with pytest.raises(ConfigurationError, match="listen"):
        async with running(worker):
            pytest.fail("a missing service must fail startup")


async def test_one_group_can_run_in_several_processes() -> None:
    started: list[str] = []
    cache = recording_job(started, "cache")
    application = Application(background=[cache])
    for process in (application.build(), Worker("scheduler", background=[cache])):
        started.clear()
        await _settled(process)
        assert started == ["cache"]


@pytest.mark.parametrize(
    "background",
    [
        pytest.param(None, id="none"),
        pytest.param(Background(), id="bare-group"),
        pytest.param(["reaper"], id="name"),
    ],
)
def test_worker_background_must_be_a_sequence_of_groups(background: object) -> None:
    with pytest.raises(ConfigurationError, match="Background"):
        Worker("scheduler", background=background)  # type: ignore[arg-type]  # invalid input under test


def test_build_takes_a_switch_instead_of_groups() -> None:
    with pytest.raises(ConfigurationError, match="background must be a bool"):
        Application().build(FastAPI(), background=[Background()])  # type: ignore[arg-type]  # invalid input under test


async def test_override_replaces_a_service_in_a_copy_of_the_worker() -> None:
    results: list[str] = []
    jobs = Background()

    @jobs.every(seconds=60)
    async def run(name: Inject[str]) -> None:
        results.append(name)

    original = Provider(scope=Scope.APP)
    original.provide(lambda: "original", provides=str)
    fake = Provider(scope=Scope.APP)
    fake.provide(lambda: "fake", provides=str)
    probes = Router()
    worker = Worker(
        "runner",
        features=[Feature(name="runs", providers=[original])],
        background=[jobs],
        routers=[probes],
    )
    overridden = worker.override(fake)
    assert (overridden.name, overridden.routers) == ("runner", (probes,))
    for process in (overridden, overridden.build(), worker):
        await _settled(process)
    assert results == ["fake", "fake", "original"]


def test_failed_listener_stops_the_process_after_an_orderly_shutdown() -> None:
    history: list[str] = []
    background = Background()
    delivering, stopping, flushing = asyncio.Event(), asyncio.Event(), asyncio.Event()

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
    async def lifespan() -> AsyncGenerator[None]:
        task = asyncio.create_task(flush())
        yield
        flushing.set()
        await task
        history.append("feature stopped")

    @background.every(seconds=60)
    async def deliver() -> None:
        delivering.set()
        await stopping.wait()
        history.append("delivery finished")

    @background.listener()
    async def sibling() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            history.append("sibling stopped")
            stopping.set()

    @background.listener()
    async def listen(service: Inject[str]) -> None:
        await delivering.wait()
        raise RuntimeError("disconnected")

    feature = Feature(name="runs", providers=[Services], lifespan=lifespan)
    app = Worker("worker", features=[feature], background=[background]).build()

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

    from fastapi_canon import Background, Feature, Inject, Worker

    listeners = Background()


    async def connection():
        yield "connected"
        print("service closed", flush=True)


    services = Provider(scope=Scope.APP)
    services.provide(connection, provides=str)


    @listeners.listener()
    async def listen(connection: Inject[str]) -> None:
        raise RuntimeError("broker disconnected")


    @asynccontextmanager
    async def lifespan():
        yield
        print("feature stopped", flush=True)


    worker = Worker(
        "worker",
        features=[Feature(name="runs", providers=[services], lifespan=lifespan)],
        background=[listeners],
    )
    app = worker.build()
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

    from fastapi_canon import Background, Worker

    jobs = Background()
    stopping = asyncio.Event()


    @jobs.listener()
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


    app = Worker("worker", background=[jobs]).build()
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

    from fastapi import APIRouter

    from fastapi_canon import Background, Feature, Worker

    listeners = Background()
    probing, stopping = asyncio.Event(), asyncio.Event()


    @listeners.listener()
    async def listen() -> None:
        await probing.wait()
        raise RuntimeError("broker disconnected")


    async def flush() -> None:
        await stopping.wait()
        await asyncio.sleep(0.01)
        print("step: flushed", flush=True)


    @asynccontextmanager
    async def feature_lifespan():
        task = asyncio.create_task(flush())
        yield
        stopping.set()
        await task
        print("step: feature stopped", flush=True)


    probes = APIRouter()


    @probes.get("/probe")
    async def probe() -> str:
        probing.set()
        await asyncio.sleep(0.5)
        print("step: probe finished", flush=True)
        return "ok"


    feature = Feature(name="runs", lifespan=feature_lifespan)
    app = Worker(
        "worker", features=[feature], background=[listeners], routers=[probes]
    ).build()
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
    for target in (app, ["--app", "checked_worker:worker"]):
        assert main(["check", "composition", *target, "--require-complete"]) == 0
    capsys.readouterr()
    assert main(["inspect", *app, "--format", "json"]) == 0
    snapshot = json.loads(capsys.readouterr().out)
    assert snapshot["service"]["name"] == "worker"
    assert [feature["name"] for feature in snapshot["features"]] == ["runs"]
