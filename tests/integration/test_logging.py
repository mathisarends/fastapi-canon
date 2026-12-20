import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from threading import Event

import httpx
import pytest
import structlog
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from fastapi_canon import APIRouter, Composition, Feature, WebSocketChannel
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import Integration
from fastapi_canon.integrations.opentelemetry import Telemetry
from fastapi_canon.logging import Logging, RequestLogging
from tests.fixtures.telemetry import SpanCapture

logger = structlog.get_logger(__name__)


async def test_concurrent_events_and_access_records_share_request_and_trace(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = FastAPI()
    barrier = asyncio.Barrier(2)

    @app.get("/lists/{item}")
    async def create(item: str) -> str:
        await barrier.wait()
        with tracer.start_as_current_span(item):
            logger.bind(tracks=24).info("playlist.created")
        return item

    with SpanCapture() as capture:
        tracer = capture.provider.get_tracer(__name__)
        composition = Composition(
            logging=Logging(service="playlists"),
            integrations=[
                Telemetry(tracer_provider=capture.provider, metrics=False, logs=False)
            ],
        )
        composition.build(app)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://test"
            ) as client,
            asyncio.timeout(5),
        ):
            responses = await asyncio.gather(
                *(
                    client.get(
                        f"/lists/private{digit}?key=secret",
                        headers={
                            "X-Request-ID": "untrusted",
                            "Authorization": "secret",
                            "traceparent": f"00-{digit * 32}-{'a' * 16}-01",
                        },
                    )
                    for digit in ("1", "2")
                )
            )
            logger.info("outside.request")
    output = capsys.readouterr().out
    assert (
        "private" not in output and "secret" not in output and "untrusted" not in output
    )
    *records, last = [json.loads(line) for line in output.splitlines()]
    assert last["event"] == "outside.request"
    assert "request_id" not in last and "trace_id" not in last
    assert len(records) == 4
    ids = [response.headers["X-Request-ID"] for response in responses]
    assert ids[0] != ids[1]
    for digit, request_id in zip(("1", "2"), ids, strict=True):
        created, access = [r for r in records if r["request_id"] == request_id]
        assert created["event"] == "playlist.created" and created["tracks"] == 24
        assert created["logger"] == __name__
        assert created["service"] == access["service"] == "playlists"
        assert created["trace_id"] == access["trace_id"] == digit * 32
        span = capture.one(f"private{digit}")
        assert span.context is not None
        assert created["span_id"] == f"{span.context.span_id:016x}"
        assert access["span_id"] != created["span_id"]
        assert access["event"] == "http.request.completed"
        assert access["route"] == "/lists/{item}" and access["status"] == 200
        assert access["duration_ms"] >= 0


@pytest.mark.parametrize("explicit", [False, True])
def test_websocket_logging_and_telemetry_follow_the_application(
    capsys: pytest.CaptureFixture[str], explicit: bool
) -> None:
    tasks = WebSocketChannel(namespace="tasks")

    @tasks.method()
    async def create(title: str) -> str:
        logger.info("task.created")
        return title

    with SpanCapture() as capture:
        telemetry = Telemetry(
            tracer_provider=capture.provider, metrics=False, logs=False
        )
        router = APIRouter()
        router.include_channel(
            tasks,
            path="/rpc",
            middleware=[telemetry.websocket_middleware()] if explicit else [],
        )
        app = Composition(
            features=[Feature(name="tasks", routers=[router])],
            logging=Logging(service="tasks"),
            integrations=[telemetry],
        ).build(FastAPI())
        with (
            TestClient(app) as client,
            client.websocket_connect("/rpc?token=secret") as socket,
        ):
            socket.send_json(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tasks.create",
                    "params": {"title": "private"},
                }
            )
            assert socket.receive_json()["result"] == "private"
        span = capture.one("tasks.create")
        assert span.context is not None
        output = capsys.readouterr().out
        assert "secret" not in output and "private" not in output
        records = [json.loads(line) for line in output.splitlines()]
        created, request, connection = [r for r in records if "connection_id" in r]
        assert created["event"] == "task.created"
        assert request["event"] == "rpc.request" and request["method"] == "tasks.create"
        assert connection["event"] == "websocket.connection"
        assert (
            created["connection_id"]
            == request["connection_id"]
            == connection["connection_id"]
        )
        assert created["request_id"] == request["request_id"]
        assert (
            created["trace_id"]
            == request["trace_id"]
            == f"{span.context.trace_id:032x}"
        )


def test_excluded_websocket_does_not_create_rpc_spans() -> None:
    tasks = WebSocketChannel(namespace="tasks")

    @tasks.method()
    async def ping() -> str:
        return "pong"

    router = APIRouter()
    router.include_channel(tasks, path="/rpc")
    with SpanCapture() as capture:
        telemetry = Telemetry(
            tracer_provider=capture.provider,
            exclude=lambda scope: scope["type"] == "websocket",
        )
        app = Composition(
            features=[Feature(name="tasks", routers=[router])], integrations=[telemetry]
        ).build(FastAPI())
        with TestClient(app) as client, client.websocket_connect("/rpc") as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "tasks.ping"})
            assert socket.receive_json()["result"] == "pong"
        assert all(span.name != "tasks.ping" for span in capture.spans)


def test_console_filters_dependencies_and_honors_named_overrides(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    app = FastAPI()
    caplog.set_level(logging.DEBUG, logger="httpcore.connection")

    @app.get("/items/{item}")
    def item() -> None:
        logger.debug("items.read", count=2)
        logging.getLogger("httpcore.connection").debug("connection noise")
        logging.getLogger("httpx").info("request noise")
        logging.getLogger("storage.client").info("client connected")
        logging.getLogger("uvicorn.access").info("duplicate")

    config = Logging(
        service="demo",
        level="DEBUG",
        format="console",
        overrides={"storage": "INFO", "uvicorn.access": "INFO"},
    )
    with TestClient(Composition(logging=config).build(app)) as client:
        response = client.get("/items/17")
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3
    assert "items.read" in lines[0] and "count=2" in lines[0]
    assert "client connected" in lines[1]
    assert "GET /items/{item}" in lines[2] and "200" in lines[2]
    assert all(f"rid={response.headers['x-request-id'][:8]}" in line for line in lines)


def test_exclude_only_success_and_keep_failure_problem_code(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = FastAPI()

    @app.get("/health")
    async def health(fail: bool = False) -> None:
        if fail:
            raise RuntimeError("private failure")

    config = Logging(
        service="demo", requests=RequestLogging(exclude_success=["/health"])
    )
    composition = Composition(logging=config, request_logging=True)
    with TestClient(composition.build(app), raise_server_exceptions=False) as client:
        ok = client.get("/health")
        failed = client.get("/health?fail=true")
    assert ok.status_code == 200 and ok.headers["x-request-id"]
    record = json.loads(capsys.readouterr().out)
    assert record["level"] == "error" and record["status"] == 500
    assert record["problem_code"] == "internal_server_error"
    assert record["request_id"] == failed.headers["x-request-id"]


def test_slow_success_is_visible_even_for_excluded_route(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = FastAPI()

    @app.get("/readiness")
    async def readiness() -> Response:
        await asyncio.sleep(0.01)
        return Response(status_code=204)

    requests = RequestLogging(exclude_success=["/readiness"], slow_ms=1)
    config = Logging(service="demo", requests=requests)
    with TestClient(Composition(logging=config).build(app)) as client:
        assert client.get("/readiness").status_code == 204
    record = json.loads(capsys.readouterr().out)
    assert record["duration_ms"] >= 1 and record["level"] == "warning"


def test_logging_lifetime_is_shared_and_reversible(
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = logging.getLogger()
    dependency = logging.getLogger("example.client")
    original = (
        root.level,
        tuple(root.handlers),
        dependency.level,
        structlog.get_config(),
    )
    composition = Composition(
        features=[Feature(name="demo")],
        logging=Logging(service="demo", overrides={"example.client": "DEBUG"}),
    )
    app = composition.build(FastAPI())
    with TestClient(app):
        assert composition.build(app) is app
        with TestClient(composition.for_test(features=["demo"]).build(FastAPI())):
            dependency.debug("connected")
        logger.info("still.active")
        finalized = Event()

        class Cleanup(Integration):
            def finalizer(self) -> Callable[[], None]:
                return finalized.set

        other = Composition(logging=Logging(service="other"), integrations=[Cleanup()])
        assert other.check(app).has_errors
        conflicting = other.build(FastAPI())
        assert not finalized.is_set()
        with (
            pytest.raises(FeatureConfigurationError, match="different"),
            TestClient(conflicting),
        ):
            pytest.fail("Conflicting logging settings must prevent startup")
        assert finalized.is_set()
    assert (
        root.level,
        tuple(root.handlers),
        dependency.level,
        structlog.get_config(),
    ) == original
    assert [
        json.loads(line)["event"] for line in capsys.readouterr().out.splitlines()
    ] == [
        "connected",
        "still.active",
    ]


def test_prebuilt_apps_use_their_own_logging_during_sequential_lifespans(
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = logging.getLogger()
    original = tuple(root.handlers), structlog.get_config()
    console = Composition(logging=Logging(service="demo", format="console")).build(
        FastAPI()
    )
    production = Composition(logging=Logging(service="demo", format="json")).build(
        FastAPI()
    )
    assert (tuple(root.handlers), structlog.get_config()) == original

    with TestClient(console):
        logger.info("development.ready")
    output = capsys.readouterr().out
    assert "development.ready" in output and not output.startswith("{")
    assert (tuple(root.handlers), structlog.get_config()) == original

    with TestClient(production):
        logger.info("production.ready")
    record = json.loads(capsys.readouterr().out)
    assert record["event"] == "production.ready" and record["service"] == "demo"
    assert (tuple(root.handlers), structlog.get_config()) == original


def test_failed_startup_restores_logging(capsys: pytest.CaptureFixture[str]) -> None:
    @asynccontextmanager
    async def startup(app: FastAPI) -> AsyncIterator[None]:
        logger.info("starting")
        if app.state.unavailable:
            raise RuntimeError("unavailable")
        yield

    root = logging.getLogger()
    original = tuple(root.handlers), structlog.get_config()
    app = FastAPI(lifespan=startup)
    app.state.unavailable = True
    Composition(logging=Logging(service="demo")).build(app)
    with pytest.raises(RuntimeError, match="unavailable"), TestClient(app):
        pytest.fail("Startup must fail")
    assert json.loads(capsys.readouterr().out)["event"] == "starting"
    assert (tuple(root.handlers), structlog.get_config()) == original


def test_failed_build_restores_logging() -> None:
    previous = structlog.get_config()
    app = FastAPI()
    with TestClient(app) as client:
        assert client.get("/").status_code == 404
        with pytest.raises(FeatureConfigurationError, match="before the app starts"):
            Composition(logging=Logging(service="late")).build(app)
    assert structlog.get_config() == previous


async def test_standalone_container_logs_exceptions_in_one_json_record(
    capsys: pytest.CaptureFixture[str],
) -> None:
    composition = Composition(logging=Logging(service="jobs"))
    async with asyncio.timeout(5), composition.container():
        try:
            raise RuntimeError("job failed")
        except RuntimeError:
            logger.exception("job.failed", attempt=2)
    record = json.loads(capsys.readouterr().out)
    assert record["event"] == "job.failed" and record["attempt"] == 2
    assert record["level"] == "error" and record["service"] == "jobs"
    assert "RuntimeError: job failed" in record["exception"]
    assert "request_id" not in record
