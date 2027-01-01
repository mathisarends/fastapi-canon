import json
import signal
import socket
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from textwrap import dedent
from threading import Timer
from typing import Any

import pytest

_MODULE = dedent(
    """
    import asyncio
    import re
    from contextlib import asynccontextmanager

    from fastapi import APIRouter

    from fastapi_canon import Application, Background, Feature, Worker
    from fastapi_canon.integrations.logging import Logging, Redaction

    failing, busy = Background(), Background()
    stopping = asyncio.Event()


    @failing.listener()
    async def listen() -> None:
        from queue_settings import failure

        raise RuntimeError(failure)


    @busy.listener()
    async def wait() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            stopping.set()


    @busy.every(seconds=60)
    async def deliver() -> None:
        print("delivery started", flush=True)
        await stopping.wait()
        print("delivery finished", flush=True)


    @asynccontextmanager
    async def lifespan():
        from queue_settings import startup

        if startup:
            raise RuntimeError(startup)
        yield
        print("feature stopped", flush=True)


    probes = APIRouter()


    @probes.get("/probe")
    async def probe() -> str:
        from queue_settings import status

        return status


    options = {
        "features": [Feature(name="runs", lifespan=lifespan)],
        "integrations": [Logging(
            stream="stderr",
            redaction=Redaction(patterns=[re.compile("token-[a-z]+")]),
        )],
    }
    api = Application(name="api", background=[busy], **options)
    listener = Worker("listener", background=[failing], **options)
    runner = Worker("runner", background=[busy], **options)
    probed = Worker("probed", background=[busy], routers=[probes], **options)
    """
)
_CONFIG = """
app = "service:api"
workers = ["service:listener", "service:runner", "service:probed"]
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "service.py").write_text(_MODULE, encoding="utf-8")
    (tmp_path / "queue_settings.py").write_text(
        'failure = "broker disconnected"\nstatus = "ok"\nstartup = ""\n',
        encoding="utf-8",
    )
    (tmp_path / "fastapi-canon.toml").write_text(_CONFIG, "utf-8")
    return tmp_path


@contextmanager
def running_worker(
    project: Path, *arguments: str, seconds: float = 60
) -> Iterator[subprocess.Popen[str]]:
    with subprocess.Popen(
        [sys.executable, "-I", "-m", "fastapi_canon", "worker", *arguments],
        cwd=project,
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
    pytest.fail(f"the worker ended before it printed {marker!r}:\n{output}")


def test_a_failed_listener_ends_the_worker_with_exit_code_one(project: Path) -> None:
    with running_worker(project, "--app", "service:listener") as process:
        output, _ = process.communicate()
    assert process.returncode == 1
    assert "broker disconnected" in output
    assert output.count('"level":"error"') == 1
    assert '"event":"job.failed"' in output
    assert '"service":"listener"' in output
    assert "feature stopped" in output
    assert "Uvicorn" not in output


def test_a_failed_startup_is_logged_with_masked_secrets(project: Path) -> None:
    with (project / "queue_settings.py").open("a", encoding="utf-8") as settings:
        settings.write('startup = "cannot connect with token-abc"\n')
    with running_worker(project, "--app", "service:runner") as process:
        output, _ = process.communicate()
    assert process.returncode == 3
    [line] = output.splitlines()
    assert '"event":"service.startup_failed"' in line
    assert '"service":"runner"' in line
    assert "cannot connect with [REDACTED]" in line
    assert "token-abc" not in line


def test_a_worker_with_routers_serves_them(project: Path) -> None:
    with running_worker(project, "--app", "service:probed", "--port", "0") as process:
        line = output_until(process, "running on")
        address = line.split("http://")[1].split()[0].rstrip('",')
        connection = HTTPConnection(address, timeout=30)
        connection.request("GET", "/probe")
        response = connection.getresponse()
        assert (response.status, response.read()) == (200, b'"ok"')
    assert '"service":"probed"' in line


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(["serve"], id="api"),
        pytest.param(["worker", "--app", "service:probed"], id="worker"),
    ],
)
def test_occupied_port_starts_no_jobs(project: Path, command: list[str]) -> None:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = str(listener.getsockname()[1])
        result = subprocess.run(
            [sys.executable, "-I", "-m", "fastapi_canon", *command, "--port", port],
            cwd=project,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    assert result.returncode == 3, result.stderr
    assert "delivery started" not in result.stdout
    assert "feature stopped" not in result.stdout


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows ends a process on SIGTERM immediately"
)
def test_sigterm_lets_a_running_job_finish(project: Path) -> None:
    with running_worker(project, "--app", "service:runner") as process:
        output_until(process, "delivery started")
        process.send_signal(signal.SIGTERM)
        output, _ = process.communicate()
    assert "delivery finished" in output
    assert "feature stopped" in output
    assert process.returncode == 0


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param([], "service:listener, service:runner", id="several-workers"),
        pytest.param(["--app", "absent:worker"], "absent", id="unknown-worker"),
        pytest.param(
            ["--app", "service:api"],
            "fastapi-canon serve --app service:api",
            id="application",
        ),
        pytest.param(
            ["--app", "service:runner", "--port", "8001"],
            "Remove --port",
            id="port-unused",
        ),
    ],
)
def test_invalid_targets_exit_with_code_two(
    project: Path,
    arguments: list[str],
    message: str,
) -> None:
    with running_worker(project, *arguments) as process:
        output, _ = process.communicate()
    assert process.returncode == 2
    assert message in output


@pytest.mark.parametrize(
    ("action", "code", "event"),
    [
        ("stop", 0, "service.stopped"),
        ("fail", 1, "job.failed"),
        ("startup", 3, "service.startup_failed"),
    ],
)
def test_the_only_configured_worker_starts_without_the_api_or_fastapi(
    tmp_path: Path, action: str, code: int, event: str
) -> None:
    (tmp_path / "api.py").write_text(
        "raise RuntimeError('API imported')", encoding="utf-8"
    )
    (tmp_path / "fastapi-canon.toml").write_text(
        'app = "api:app"\nworkers = ["scheduler:scheduler"]', encoding="utf-8"
    )
    (tmp_path / "scheduler.py").write_text(
        dedent(f"""
        import signal
        import sys
        from contextlib import asynccontextmanager
        from fastapi import FastAPI
        from fastapi_canon import Background, Feature, Worker
        from fastapi_canon.integrations.logging import Logging

        def observe(frame, event, arg):
            if event == "call" and frame.f_code is FastAPI.__init__.__code__:
                raise RuntimeError("constructed a FastAPI application")

        sys.setprofile(observe)
        jobs = Background()

        @jobs.listener()
        async def listen():
            if {action!r} == "fail":
                raise RuntimeError("queue unavailable")
            signal.raise_signal(signal.SIGINT)

        @asynccontextmanager
        async def startup():
            if {action!r} == "startup":
                raise RuntimeError("startup failed")
            try:
                yield
            finally:
                print("closed")

        scheduler = Worker(
            "scheduler",
            background=[jobs],
            features=[Feature(name="queue", lifespan=startup)],
            integrations=[Logging()],
        )
    """),
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-I", "-m", "fastapi_canon", "worker"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == code, result.stderr
    assert event in result.stderr
    assert '"service":"scheduler"' in result.stderr
    assert "Uvicorn" not in result.stderr
    assert ("closed" in result.stdout) == (action != "startup")


def _run(project: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "fastapi_canon", *arguments],
        cwd=project,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_serve_names_the_command_for_a_worker(project: Path) -> None:
    result = _run(project, "serve", "--app", "service:runner")
    assert result.returncode == 2
    assert "fastapi-canon worker --app service:runner" in result.stderr


def _check(project: Path, *arguments: str) -> tuple[int, dict[str, Any]]:
    result = _run(project, "check", "composition", "--format", "json", *arguments)
    (application,) = json.loads(result.stdout)["applications"]
    return result.returncode, application["report"]


def _statuses(report: dict[str, Any]) -> dict[str, str]:
    return {check["name"]: check["status"] for check in report["checks"]}


_BROKEN_WORKER = """
from fastapi_canon import Background, Inject, Worker

jobs = Background()


@jobs.listener()
async def listen(queue: Inject[float]) -> None: ...


worker = Worker("broken", background=[jobs])
"""


def test_check_covers_the_application_and_every_configured_worker(
    project: Path,
) -> None:
    (project / "broken.py").write_text(_BROKEN_WORKER, encoding="utf-8")
    code, report = _check(project)
    assert code == 0
    assert (
        _statuses(report).items()
        >= {
            "providers": "passed",
            "workers.listener": "passed",
            "workers.runner": "passed",
            "workers.probed": "passed",
        }.items()
    )

    (project / "fastapi-canon.toml").write_text(
        'app = "service:api"\nworkers = ["service:runner", "broken:worker"]\n', "utf-8"
    )
    code, report = _check(project)
    assert code == 1
    statuses = _statuses(report)
    assert (statuses["workers.runner"], statuses["workers.broken"]) == (
        "passed",
        "failed",
    )
    (issue,) = report["issues"]
    assert issue["message"].startswith("Worker 'broken': ")
    assert "listen" in issue["message"]

    code, report = _check(project, "--app", "service:runner")
    assert code == 0
    assert "workers.broken" not in _statuses(report)


def test_check_accepts_a_project_that_only_has_workers(project: Path) -> None:
    (project / "fastapi-canon.toml").write_text(
        'workers = ["service:runner"]\n', encoding="utf-8"
    )
    code, report = _check(project, "--require-complete")
    assert (code, _statuses(report)) == (0, {"workers.runner": "passed"})


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(["worker"], id="worker"),
        pytest.param(["check", "composition"], id="check"),
    ],
)
@pytest.mark.parametrize("workers", ['"service:runner"', "[1]", '[""]'])
def test_workers_must_be_an_array_of_targets(
    project: Path, workers: str, command: list[str]
) -> None:
    (project / "fastapi-canon.toml").write_text(f"workers = {workers}\n", "utf-8")
    result = _run(project, *command)
    assert result.returncode == 2
    assert "workers must be an array of module:worker" in result.stderr
