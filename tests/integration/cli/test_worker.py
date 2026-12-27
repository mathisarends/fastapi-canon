import signal
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from textwrap import dedent
from threading import Timer

import pytest

from fastapi_canon.cli import main

_MODULE = dedent(
    """
    import asyncio
    from contextlib import asynccontextmanager

    from fastapi import APIRouter, FastAPI

    from fastapi_canon import Background, Composition, Feature, Worker
    from fastapi_canon.integrations import Logging

    failing, busy = Background(), Background()
    stopping = asyncio.Event()


    @failing.listener()
    async def listen() -> None:
        raise RuntimeError("broker disconnected")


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
    async def lifespan(_app):
        yield
        print("feature stopped", flush=True)


    probes = APIRouter()


    @probes.get("/probe")
    async def probe() -> str:
        return "ok"


    composition = Composition(
        service="api",
        logging=Logging(stream="stderr"),
        features=[Feature(name="runs", lifespan=lifespan)],
        workers=[
            Worker("failing", background=[failing]),
            Worker("busy", background=[busy]),
            Worker("probed", routers=[probes]),
        ],
    )
    app = composition.build(FastAPI())
    """
)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "service.py").write_text(_MODULE, encoding="utf-8")
    (tmp_path / "fastapi-canon.toml").write_text('app = "service:app"\n', "utf-8")
    return tmp_path


@contextmanager
def running_worker(
    project: Path, *arguments: str, seconds: float = 60
) -> Iterator[subprocess.Popen[str]]:
    with subprocess.Popen(
        [sys.executable, "-m", "fastapi_canon", "worker", *arguments],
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
    with running_worker(project, "failing") as process:
        output, _ = process.communicate()
    assert process.returncode == 1
    assert "broker disconnected" in output
    assert '"service":"failing"' in output
    assert "feature stopped" in output
    assert "Uvicorn" not in output


def test_a_worker_with_routers_serves_them(project: Path) -> None:
    with running_worker(project, "probed", "--port", "0") as process:
        line = output_until(process, "running on")
        address = line.split("http://")[1].split()[0].rstrip('",')
        connection = HTTPConnection(address, timeout=30)
        connection.request("GET", "/probe")
        response = connection.getresponse()
        assert (response.status, response.read()) == (200, b'"ok"')
    assert '"service":"probed"' in line


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows ends a process on SIGTERM immediately"
)
def test_sigterm_lets_a_running_job_finish(project: Path) -> None:
    with running_worker(project, "busy") as process:
        output_until(process, "delivery started")
        process.send_signal(signal.SIGTERM)
        output, _ = process.communicate()
    assert "delivery finished" in output
    assert "feature stopped" in output
    assert process.returncode == 0


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param(["missing"], "no worker 'missing'", id="unknown-worker"),
        pytest.param(["busy", "--port", "8001"], "Remove --port", id="port-unused"),
        pytest.param(["busy", "--app", "absent:app"], "absent", id="unknown-app"),
    ],
)
def test_invalid_targets_exit_with_code_two(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    message: str,
) -> None:
    monkeypatch.chdir(project)
    monkeypatch.syspath_prepend(project)
    assert main(["worker", *arguments]) == 2
    assert message in capsys.readouterr().err
