import json
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from textwrap import dedent
from threading import Timer

import pytest
from websockets.sync.client import connect

from fastapi_canon.cli import main

_MODULE = dedent(
    """
    from fastapi import FastAPI

    from fastapi_canon import Composition, Feature, Router
    from fastapi_canon.integrations import Logging

    router = Router(namespace="health")


    @router.get("/health")
    async def health() -> str:
        return "ok"


    @router.ws.method()
    async def ping() -> str:
        return "pong"


    composition = Composition(
        service="shop-api",
        logging=Logging(stream="stderr"),
        features=[Feature(name="health", routers=[router])],
    )
    app = composition.build(FastAPI())
    plain = FastAPI()
    """
)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "shop.py").write_text(_MODULE, encoding="utf-8")
    (tmp_path / "fastapi-canon.toml").write_text('app = "shop:app"\n', "utf-8")
    return tmp_path


@contextmanager
def serving(project: Path) -> Iterator[subprocess.Popen[str]]:
    with subprocess.Popen(
        [sys.executable, "-m", "fastapi_canon", "serve", "--port", "0"],
        cwd=project,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    ) as process:
        watchdog = Timer(60, process.kill)
        watchdog.start()
        try:
            yield process
        finally:
            watchdog.cancel()
            process.kill()


def test_serve_answers_requests_and_logs_as_the_service(project: Path) -> None:
    with serving(project) as process:
        assert process.stdout is not None
        line = next(line for line in process.stdout if "running on" in line)
        address = line.split("http://")[1].split()[0].rstrip('",')
        connection = HTTPConnection(address, timeout=30)
        connection.request("GET", "/health")
        response = connection.getresponse()
        assert (response.status, response.read()) == (200, b'"ok"')
        with connect(f"ws://{address}/ws", proxy=None, open_timeout=10) as client:
            client.send('{"jsonrpc":"2.0","id":1,"method":"health.ping"}')
            assert json.loads(client.recv(timeout=10))["result"] == "pong"
    assert '"service":"shop-api"' in line


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param(["--app", "absent:app"], "absent", id="unknown-app"),
        pytest.param(["--app", "shop:plain"], "Build a Composition", id="no-canon"),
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
    assert main(["serve", *arguments]) == 2
    assert message in capsys.readouterr().err
