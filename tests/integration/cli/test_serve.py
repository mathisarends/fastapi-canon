import json
import socket
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from pathlib import Path
from textwrap import dedent
from threading import Timer

import pytest
from websockets.sync.client import connect

_MODULE = dedent(
    """
    from fastapi import FastAPI

    from fastapi_canon import Application, Feature, Router
    from fastapi_canon.integrations.logging import Logging

    router = Router(namespace="health")


    @router.get("/health")
    async def health() -> str:
        from wording import status

        return status


    @router.get("/broken")
    async def broken() -> None:
        raise RuntimeError("Bearer upstream-credential")


    @router.ws.method()
    async def ping() -> str:
        return "pong"


    composition = Application(
        service="shop-api",
        integrations=[Logging(stream="stderr")],
        features=[Feature(name="health", routers=[router])],
    )
    app = composition.build(FastAPI())
    plain = FastAPI()
    """
)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "shop.py").write_text(_MODULE, encoding="utf-8")
    (tmp_path / "wording.py").write_text('status = "ok"\n', encoding="utf-8")
    (tmp_path / "fastapi-canon.toml").write_text('app = "shop:app"\n', "utf-8")
    return tmp_path


@contextmanager
def serving(project: Path, *arguments: str) -> Iterator[subprocess.Popen[str]]:
    with subprocess.Popen(
        [sys.executable, "-m", "fastapi_canon", "serve", "--port", "0", *arguments],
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
        started = json.loads(_line_with(process, "service.started"))
        assert started["service"] == "shop-api"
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


def test_serve_logs_one_error_for_an_unhandled_exception(project: Path) -> None:
    with serving(project) as process:
        assert process.stdout is not None
        address = _address(_line_with(process, "running on"))
        with closing(HTTPConnection(address, timeout=30)) as connection:
            connection.request("GET", "/broken")
            access = json.loads(next(process.stdout))
            diagnostic = json.loads(next(process.stdout))
            response = connection.getresponse()
            assert response.status == 500
            request_id = response.headers["X-Request-ID"]
            response.read()
        assert _health(address) == b'"ok"'
        healthy = json.loads(next(process.stdout))
    assert healthy["event"] == "http.request.completed" and healthy["status"] == 200
    assert access["event"] == "http.request.completed"
    assert access["level"] == "warning" and access["outcome"] == "error"
    assert access["status"] == 500 and access["request_id"] == request_id
    assert diagnostic["logger"] == "uvicorn.error" and diagnostic["level"] == "error"
    assert "RuntimeError: Bearer [REDACTED]" in diagnostic["exception"]
    assert "upstream-credential" not in diagnostic["exception"]


def test_serve_uses_one_ephemeral_port_for_localhost(project: Path) -> None:
    addresses = socket.getaddrinfo("localhost", 0, type=socket.SOCK_STREAM)
    with serving(project, "--host", "localhost") as process:
        assert process.stdout is not None
        line = next(line for line in process.stdout if "running on" in line)
        port = int(line.split("http://localhost:")[1].split()[0])
        assert port > 0
        for _, _, _, _, address in addresses:
            connection = HTTPConnection(address[0], port, timeout=10)
            connection.request("GET", "/health")
            response = connection.getresponse()
            assert (response.status, response.read()) == (200, b'"ok"')
            connection.close()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Uvicorn restarts with Ctrl+C on Windows, which needs an attached console",
)
def test_reload_restarts_the_server_after_a_source_change(project: Path) -> None:
    with serving(project, "--reload") as process:
        address = _address(_line_with(process, "running on"))
        assert _health(address) == b'"ok"'
        (project / "wording.py").write_text('status = "changed"\n', encoding="utf-8")
        restarted = _line_with(process, "running on")
        assert _health(address) == b'"changed"'
    assert '"service":"shop-api"' in restarted


@pytest.mark.skipif(
    sys.platform != "win32", reason="Only Windows ties a socket to one event loop"
)
def test_reload_can_pass_its_sockets_to_the_next_process(project: Path) -> None:
    (project / "wording.py").write_text(
        "import asyncio\n\nstatus = type(asyncio.get_running_loop()).__name__\n",
        encoding="utf-8",
    )
    with serving(project, "--reload") as process:
        address = _address(_line_with(process, "running on"))
        assert _health(address) == b'"_WindowsSelectorEventLoop"'


def _line_with(process: subprocess.Popen[str], marker: str) -> str:
    assert process.stdout is not None
    return next(line for line in process.stdout if marker in line)


def _address(line: str) -> str:
    return line.split("http://")[1].split()[0].rstrip('",')


def _health(address: str) -> bytes:
    connection = HTTPConnection(address, timeout=30)
    connection.request("GET", "/health")
    return connection.getresponse().read()


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param(["--app", "absent:app"], "absent", id="unknown-app"),
        pytest.param(["--app", "shop:plain"], "Build an Application", id="no-canon"),
    ],
)
def test_invalid_targets_exit_with_code_two(
    project: Path,
    arguments: list[str],
    message: str,
) -> None:
    with serving(project, *arguments) as process:
        output, _ = process.communicate()
    assert process.returncode == 2
    assert message in output
