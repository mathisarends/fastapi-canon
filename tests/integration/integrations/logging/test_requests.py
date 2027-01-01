import asyncio
import json
import logging
import socket
import subprocess
import sys
import textwrap
from collections.abc import AsyncIterator

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from starlette.background import BackgroundTask
from starlette.responses import Response
from starlette.types import Message, Scope

from fastapi_canon import Application, Error, ErrorOptions, Feature, Router
from fastapi_canon.error.registry import ErrorRegistry
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.logging import AccessLog, Logging, RequestLogging
from tests.fixtures.lifetimes import uvicorn_running


class TaskNotFound(Exception):
    pass


def application(*, normalize: bool = True) -> FastAPI:
    app = FastAPI()

    @app.get("/tasks/{task_id}")
    async def task(task_id: int) -> dict[str, int]:
        if task_id == 0:
            raise TaskNotFound
        if task_id == -1:
            raise RuntimeError("private failure")
        return {"id": task_id}

    ErrorRegistry(
        type_base="https://example.test/problems",
        errors=[
            Error(
                error=TaskNotFound,
                status=404,
                code="task_not_found",
                title="Missing",
            )
        ],
    ).install(app, include_unhandled_errors=normalize)
    return Application(
        errors=ErrorOptions(include_unhandled_errors=normalize),
        integrations=[AccessLog()],
    ).build(app)


@pytest.mark.parametrize(
    ("path", "status", "route", "code", "outcome", "level"),
    [
        ("/tasks/1?secret=hidden", 200, "/tasks/{task_id}", None, "ok", "INFO"),
        ("/tasks/0", 404, "/tasks/{task_id}", "task_not_found", "error", "INFO"),
        ("/absent?secret=hidden", 404, None, "http_404", "error", "INFO"),
        (
            "/tasks/invalid",
            422,
            "/tasks/{task_id}",
            "validation_error",
            "error",
            "INFO",
        ),
        ("/tasks/-1", 500, "/tasks/{task_id}", "internal_error", "error", "WARNING"),
    ],
)
def test_completion_fields(
    caplog: pytest.LogCaptureFixture,
    path: str,
    status: int,
    route: str | None,
    code: str | None,
    outcome: str,
    level: str,
) -> None:
    caplog.set_level(logging.INFO, logger="fastapi_canon.access")
    with TestClient(application(), raise_server_exceptions=False) as client:
        response = client.get(path, headers={"Authorization": "hidden"})
    assert response.status_code == status
    records = [r for r in caplog.records if r.name == "fastapi_canon.access"]
    assert len(records) == 1
    record = records[0]
    fields = vars(record)
    assert fields["event"] == "http.request.completed"
    assert record.levelname == level
    assert fields["method"] == "GET"
    assert fields["route"] == route
    assert fields["status"] == status
    assert fields["outcome"] == outcome
    assert (fields["operation"] is None) == (route is None)
    assert fields["duration_ms"] >= 0
    assert record.exc_info is None
    assert fields.get("problem_code") == code
    assert ("problem_code" in fields) is (code is not None)
    assert not hasattr(record, "trace_id") and not hasattr(record, "span_id")
    assert "hidden" not in str(fields)
    assert not any(r.exc_info for r in caplog.records)


@pytest.mark.parametrize("normalize", [True, False])
@pytest.mark.parametrize("slow_ms", [None, 0.000001])
def test_warning_threshold_keeps_one_error_per_failure(
    capsys: pytest.CaptureFixture[str], slow_ms: float | None, normalize: bool
) -> None:
    app = FastAPI()

    @app.get("/failed")
    async def failed() -> Response:
        return Response(status_code=500)

    @app.get("/unavailable")
    async def unavailable() -> None:
        raise HTTPException(503, "database unavailable")

    @app.get("/invalid", response_model=int)
    async def invalid() -> object:
        return "invalid response"

    @app.get("/crash")
    async def crash() -> None:
        raise RuntimeError("private failure")

    logs = Logging(
        level="WARNING", requests=RequestLogging(slow_ms=slow_ms, slow="ERROR")
    )
    app = Application(
        name="api",
        errors=ErrorOptions(include_unhandled_errors=normalize),
        integrations=[logs],
    ).build(app)
    with TestClient(app, raise_server_exceptions=False) as client:
        for path in ("/failed", "/unavailable", "/invalid", "/crash"):
            assert client.get(path).status_code >= 500
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [(r["logger"], r["level"], r.get("route")) for r in records] == [
        ("fastapi_canon.access", "error", "/failed"),
        ("fastapi_canon.access", "error", "/unavailable"),
        ("fastapi_canon.error.handlers", "error", None),
        ("fastapi_canon.access", "warning", "/invalid"),
        ("fastapi_canon.access", "warning", "/crash"),
    ]


def test_disabled_by_default(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="fastapi_canon.access")
    with TestClient(Application().build(FastAPI())) as client:
        assert client.get("/absent").status_code == 404
    assert not [r for r in caplog.records if r.name == "fastapi_canon.access"]


def test_included_router_logs_complete_template_without_telemetry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="fastapi_canon.access")
    router = Router(namespace="tasks")

    @router.get("/tasks/{task_id:int}")
    async def task(task_id: int) -> int:
        return task_id

    app = Application(
        features=(Feature(name="tasks", routers=[router]),),
        router_factory=lambda: Router(prefix="/api/v1"),
        integrations=[AccessLog()],
    ).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/api/v1/tasks/17").json() == 17
    records = [r for r in caplog.records if r.name == "fastapi_canon.access"]
    assert len(records) == 1
    assert vars(records[0])["route"] == "/api/v1/tasks/{task_id}"
    assert vars(records[0])["operation"] == "tasks.task"


def test_event_stream_records_use_the_declared_route_name(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="fastapi_canon.access")
    router = Router(namespace="session")

    @router.sse.get("/updates", name="watch")
    async def session_updates() -> AsyncIterator[int]:
        yield 1
        raise TaskNotFound

    app = Application(
        features=[Feature(name="session", routers=[router])], integrations=[AccessLog()]
    ).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/updates").status_code == 200
    (access,) = [r for r in caplog.records if r.name == "fastapi_canon.access"]
    assert vars(access)["operation"] == "session.watch"
    assert "SSE operation session.watch failed" in caplog.messages


@pytest.mark.parametrize(
    ("fail", "outcome", "code"),
    [(False, "ok", None), (True, "error", "task_not_found")],
)
def test_stream_and_http_report_distinct_outcomes(
    capsys: pytest.CaptureFixture[str], fail: bool, outcome: str, code: str | None
) -> None:
    router = Router(namespace="session")
    missing = Error(error=TaskNotFound, status=404, code="task_not_found")

    @router.sse.get("/events", raises=[missing])
    async def watch() -> AsyncIterator[str]:
        yield "private-payload"
        if fail:
            raise TaskNotFound

    app = Application(
        features=[Feature(name="session", routers=[router])],
        name="stream",
        integrations=[Logging()],
    ).build(FastAPI())
    with TestClient(app) as client:
        response = client.get("/events")
    assert response.status_code == 200 and "private-payload" in response.text
    output = capsys.readouterr().err
    assert "private-payload" not in output
    stream, access = map(json.loads, output.splitlines())
    assert stream["event"] == "sse.stream.completed"
    assert stream["operation"] == access["operation"] == "session.watch"
    assert (
        stream["request_id"] == access["request_id"] == response.headers["X-Request-ID"]
    )
    assert stream["outcome"] == outcome
    assert stream.get("problem_code") == code
    assert access["level"] == "info"
    assert access["outcome"] == "ok" and "problem_code" not in access


def test_stream_duration_stops_before_background_tasks(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="fastapi_canon.access")
    app = FastAPI()
    background_records: list[logging.LogRecord] = []

    async def chunks() -> AsyncIterator[bytes]:
        yield b"first"
        await asyncio.sleep(0.02)
        yield b"last"

    async def background() -> None:
        background_records.extend(
            r for r in caplog.records if r.name == "fastapi_canon.access"
        )
        await asyncio.sleep(0.02)

    @app.get("/stream")
    async def stream() -> StreamingResponse:
        return StreamingResponse(chunks(), background=BackgroundTask(background))

    ErrorRegistry(errors=[], type_base="https://example.test/problems").install(app)
    Application(integrations=[AccessLog()]).build(app)
    with TestClient(app) as client:
        assert client.get("/stream").content == b"firstlast"
    assert len(background_records) == 1
    record = background_records[0]
    assert (
        vars(record)["event"] == "http.request.completed"
        and vars(record)["status"] == 200
    )
    assert vars(record)["duration_ms"] >= 20
    assert len([r for r in caplog.records if r.name == record.name]) == 1


@pytest.mark.parametrize(
    ("config", "status", "level"),
    [
        pytest.param(None, 200, logging.WARNING, id="own-handlers"),
        pytest.param(
            Logging(requests=RequestLogging(exclude_success=["/stream"])),
            200,
            logging.WARNING,
            id="excluded-route",
        ),
        pytest.param(Logging(), 503, logging.WARNING, id="server-error"),
        pytest.param(
            Logging(
                requests=RequestLogging(
                    server_error="ERROR",
                    slow_ms=0.000001,
                    slow="WARNING",
                    aborted="INFO",
                )
            ),
            503,
            logging.INFO,
            id="aborted-overrides-slow-and-status",
        ),
    ],
)
def test_stream_failure_after_headers_is_aborted(
    caplog: pytest.LogCaptureFixture, config: Logging | None, status: int, level: int
) -> None:
    caplog.set_level(logging.INFO, logger="fastapi_canon.access")
    app = FastAPI()

    async def chunks() -> AsyncIterator[bytes]:
        yield b"first"
        raise RuntimeError("stream failed")

    @app.get("/stream")
    async def stream() -> StreamingResponse:
        return StreamingResponse(chunks(), status_code=status)

    ErrorRegistry(errors=[], type_base="https://example.test/problems").install(app)
    Application(
        name="stream",
        integrations=[config if config is not None else AccessLog()],
    ).build(app)
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/stream").status_code == status
    records = [r for r in caplog.records if r.name == "fastapi_canon.access"]
    assert len(records) == 1
    assert vars(records[0])["event"] == "http.request.aborted"
    assert records[0].levelno == level
    assert vars(records[0])["outcome"] == "aborted"
    assert vars(records[0])["status"] == status
    assert vars(records[0])["route"] == "/stream"
    assert records[0].exc_info is None
    assert not hasattr(records[0], "problem_code")


@pytest.mark.parametrize(
    ("fail_on", "sent_status"),
    [("http.response.start", None), ("http.response.body", 201)],
)
async def test_send_failure_records_only_successfully_sent_status(
    caplog: pytest.LogCaptureFixture, fail_on: str, sent_status: int | None
) -> None:
    caplog.set_level(logging.INFO, logger="fastapi_canon.access")
    app = FastAPI()

    @app.get("/")
    async def index() -> Response:
        return Response(b"ok", status_code=201)

    Application(integrations=[AccessLog()]).build(app)
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "path": "/",
        "root_path": "",
        "scheme": "http",
        "query_string": b"",
        "headers": [],
    }

    async def receive() -> Message:
        return {"type": "http.request", "body": b""}

    async def send(message: Message) -> None:
        if message["type"] == fail_on:
            raise OSError("connection lost")

    async with asyncio.timeout(3):
        with pytest.raises(OSError, match="connection lost"):
            await app(scope, receive, send)
    records = [r for r in caplog.records if r.name == "fastapi_canon.access"]
    assert len(records) == 1
    assert vars(records[0])["event"] == "http.request.aborted"
    assert records[0].levelno == logging.WARNING
    assert vars(records[0])["outcome"] == "aborted"
    assert vars(records[0])["status"] == sent_status


def test_composition_logging_identity_and_late_installation() -> None:
    composition = Application(integrations=[AccessLog()])
    app = composition.build(FastAPI())
    assert composition.build(app) is app
    with pytest.raises(FeatureConfigurationError, match="different composition"):
        Application().build(app)
    late = FastAPI()
    with TestClient(late) as client:
        assert client.get("/").status_code == 404
        with pytest.raises(FeatureConfigurationError, match="before the app starts"):
            Application(integrations=[AccessLog()]).build(late)


@pytest.mark.parametrize("failure", ["renderer", "response_validation"])
def test_consumed_exceptions_retain_one_diagnostic(
    caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    caplog.set_level(logging.INFO)
    app = FastAPI()

    def broken_detail(exception: TaskNotFound) -> str:
        raise RuntimeError("renderer diagnosis")

    @app.get("/broken", response_model=int)
    async def broken() -> object:
        if failure == "renderer":
            raise TaskNotFound
        return "invalid response"

    ErrorRegistry(
        type_base="https://example.test/problems",
        errors=[
            Error(
                error=TaskNotFound,
                status=404,
                code="missing",
                title="Missing",
                detail=broken_detail,
            )
        ],
    ).install(app)
    Application(integrations=[AccessLog()]).build(app)
    with TestClient(app) as client:
        response = client.get("/broken")
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    diagnostics = [r for r in caplog.records if r.exc_info]
    assert len(diagnostics) == 1
    assert diagnostics[0].name == "fastapi_canon.error.handlers"
    records = [r for r in caplog.records if r.name == "fastapi_canon.access"]
    assert len(records) == 1
    assert vars(records[0])["status"] == 500
    assert vars(records[0])["problem_code"] == "internal_error"
    assert records[0].exc_info is None


@pytest.mark.parametrize("normalize", [True, False])
async def test_uvicorn_owns_one_propagated_traceback(
    caplog: pytest.LogCaptureFixture, normalize: bool
) -> None:
    caplog.set_level(logging.INFO)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                application(normalize=normalize),
                log_config=None,
                access_log=False,
                lifespan="off",
                ws="none",
            )
        )
        async with uvicorn_running(server, listener), asyncio.timeout(5):
            while not server.started:
                await asyncio.sleep(0.01)
            async with httpx.AsyncClient() as client:
                response = await client.get(f"http://127.0.0.1:{port}/tasks/-1")
            assert response.status_code == 500
    diagnostics = [r for r in caplog.records if r.exc_info]
    assert len(diagnostics) == 1
    assert diagnostics[0].name == "uvicorn.error"
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == diagnostics
    exc_info = diagnostics[0].exc_info
    assert exc_info
    assert isinstance(exc_info[1], RuntimeError)
    records = [r for r in caplog.records if r.name == "fastapi_canon.access"]
    assert len(records) == 1 and vars(records[0])["status"] == 500
    assert records[0].levelno == logging.WARNING
    assert vars(records[0])["event"] == "http.request.completed"


def test_access_log_without_structlog_or_optional_telemetry_runtimes() -> None:
    script = textwrap.dedent("""
        import importlib.abc
        import sys

        class NoOptionalLogging(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path, target=None):
                blocked = (
                    'structlog',
                    'opentelemetry.sdk', 'opentelemetry.instrumentation',
                    'opentelemetry.exporter', 'fastapi_canon.integrations.opentelemetry',
                )
                if any(fullname == name or fullname.startswith(name + '.') for name in blocked):
                    raise ModuleNotFoundError(fullname)

        sys.meta_path.insert(0, NoOptionalLogging())
        # Recent FastAPI requires the API, but Canon needs none of the optional
        # instrumentation, SDK or exporter packages to log a request.
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import logging
        from fastapi_canon import Application
        records = []
        class Capture(logging.Handler):
            def emit(self, record):
                records.append(record)
        logger = logging.getLogger('fastapi_canon.access')
        logger.setLevel(logging.INFO)
        logger.addHandler(Capture())
        from fastapi_canon.integrations.logging import AccessLog
        app = Application(integrations=[AccessLog()]).build(FastAPI())
        with TestClient(app) as client:
            assert client.get('/missing').status_code == 404
        assert len(records) == 1
        assert records[0].event == 'http.request.completed'
        assert not hasattr(records[0], 'trace_id')
    """)
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
