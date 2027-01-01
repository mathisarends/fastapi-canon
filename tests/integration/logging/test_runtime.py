import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from io import StringIO
from threading import Event
from typing import Literal
from urllib.parse import quote
from uuid import UUID

import httpx
import pytest
import structlog
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from pydantic import BaseModel, SecretBytes, SecretStr
from starlette.responses import PlainTextResponse
from structlog.contextvars import bind_contextvars, bound_contextvars, get_contextvars

from fastapi_canon import (
    Application,
    Feature,
    Router,
    Service,
    WebSocket,
    Worker,
    inspect_app,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import Integration
from fastapi_canon.integrations.logging import Logging, Redaction, RequestLogging
from fastapi_canon.integrations.opentelemetry import SdkProviders, Telemetry
from fastapi_canon.integrations.settings import Settings
from tests.fixtures.telemetry import SpanCapture

logger = structlog.get_logger(__name__)


def test_worker_and_app_share_one_service_and_restore_after_failure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    service = Service(name="api", version="1.2", environment="test")
    logs = Logging(stream="stderr", fields={"schema_version": 3})
    app = Application(
        name=service.name,
        version=service.version,
        environment=service.environment,
        integrations=[logs],
    ).build(FastAPI())
    assert inspect_app(app).service == service
    with pytest.raises(RuntimeError, match="stopped"), logs.activate(service):
        logger.info("before", service="other", schema_version=4)
        with TestClient(app) as client:
            assert client.get("/absent").status_code == 404
        logger.info("after")
        raise RuntimeError("stopped")
    with logs.activate("cli"):
        logger.info("cli")
    output = capsys.readouterr()
    assert output.out == ""
    before, request, after, cli = map(json.loads, output.err.splitlines())
    assert [before["event"], request["event"], after["event"]] == [
        "before",
        "http.request.completed",
        "after",
    ]
    for record in (before, request, after):
        assert record["service"] == "api"
        assert record["service_version"] == "1.2" and record["environment"] == "test"
        assert record["service_instance_id"] == service.instance_id
        assert record["schema_version"] == 3
    assert cli["service"] == "cli"
    assert "service_version" not in cli and "environment" not in cli


def test_extra_allowlist_and_custom_rules_apply_after_stdlib_interpolation(
    capsys: pytest.CaptureFixture[str],
) -> None:
    logs = Logging(
        include_extra=["attempt", "details"],
        redaction=Redaction(
            keys=["x-provider-secret"],
            query_params=["signature"],
            patterns=[re.compile(r"prov_[a-z]+")],
        ),
    )
    details = {
        "X_PROVIDER_SECRET": "hidden-key",
        "cookies": [{"Set-Cookie": "hidden-cookie"}],
        "values": (SecretStr("hidden"), SecretBytes(b"hidden")),
    }
    with logs.activate("cli"):
        logging.getLogger("payments").warning(
            "retry %s",
            "https://example.test/prov_hidden?ok=1&Signature=hidden&access%5ftoken=hidden",
            extra={"attempt": 2, "body": "hidden", "details": details},
        )
    output = capsys.readouterr().err
    assert "hidden" not in output
    record = json.loads(output)
    assert record["attempt"] == 2 and "body" not in record
    assert record["event"] == (
        "retry https://example.test/[REDACTED]?ok=1&Signature=[REDACTED]&access%5ftoken=[REDACTED]"
    )
    assert record["details"]["values"] == ["[REDACTED]", "[REDACTED]"]
    assert details["X_PROVIDER_SECRET"] == "hidden-key"


def test_recursive_values_do_not_lose_the_event(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cycle: list[object] = []
    cycle.append(cycle)
    with Logging().activate("cli"):
        logger.info("cycle", items=cycle)
    assert json.loads(capsys.readouterr().err)["items"] == ["[REDACTED]"]


def test_formatter_failure_does_not_dump_the_original_record(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with Logging(exclusive=True).activate("cli"):
        logging.getLogger("payments").warning("%d", "Bearer sensitive-data")
    output = capsys.readouterr()
    assert "sensitive-data" not in output.err + output.out
    assert "could not emit" in output.err


@pytest.mark.parametrize("fmt", ["json", "console"])
def test_secrets_are_masked_in_application_fields_and_exceptions(
    capsys: pytest.CaptureFixture[str], fmt: Literal["json", "console"]
) -> None:
    config = Logging(
        format=fmt, redaction=Redaction(secrets=[SecretStr("sample-known/value")])
    )
    with TestClient(Application(name="demo", integrations=[config]).build(FastAPI())):
        try:
            raise RuntimeError(
                "Bearer sample-exception from postgresql://u:sample-password@db/x "
                "with sample-known%2Fvalue"
            )
        except RuntimeError:
            logger.exception(
                "provider.call",
                headers=[{"X-Api-Key": "sample-key", "Authorization": "sample-header"}],
                url="https://example.test/?api_key=sample-query&attempt=2",
                body='{"password": "sample-body"}',
                note="sample-known/value",
            )
    output = capsys.readouterr().err
    assert "sample-" not in output
    assert "provider.call" in output and "attempt=2" in output
    assert "RuntimeError" in output and "[REDACTED]" in output


@pytest.mark.parametrize("fmt", ["json", "console"])
def test_running_handlers_mask_settings_loaded_and_rotated_after_startup(
    capsys: pytest.CaptureFixture[str], fmt: Literal["json", "console"]
) -> None:
    class WorkerSettings(Settings):
        signing: SecretStr

    logs = Logging(format=fmt, exclusive=True)
    with logs.activate("worker"):
        logger.info("worker.started")
        previous = WorkerSettings(signing=SecretStr(f"original/{fmt} key"))
        logging.getLogger("client").warning(
            "sent %s", previous.signing.get_secret_value()
        )
        current = WorkerSettings(signing=SecretStr(f"replacement/{fmt} key"))
        try:
            encoded = quote(previous.signing.get_secret_value(), safe="")
            raise RuntimeError(f"rejected {encoded}")
        except RuntimeError:
            logger.exception("call.failed", detail=current.signing.get_secret_value())
    output = capsys.readouterr().err
    assert "original" not in output and "replacement" not in output
    assert "sent [REDACTED]" in output and "rejected [REDACTED]" in output
    assert "call.failed" in output and output.count("[REDACTED]") == 3


async def test_concurrent_events_and_access_records_share_request_and_trace(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = FastAPI()
    barrier = asyncio.Barrier(2)

    @app.get("/lists/{item}", operation_id="playlists.create")
    async def create(item: str) -> str:
        await barrier.wait()
        with tracer.start_as_current_span(item):
            logger.bind(tracks=24).info("playlist.created")
        return item

    with SpanCapture() as capture:
        tracer = capture.provider.get_tracer(__name__)
        composition = Application(
            name="playlists",
            integrations=[
                Logging(),
                Telemetry(
                    sdk=SdkProviders(tracer_provider=capture.provider),
                    metrics=False,
                    logs=False,
                ),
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
    output = capsys.readouterr().err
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
        assert access["operation"] == "playlists.create" and access["outcome"] == "ok"
        assert access["duration_ms"] >= 0


@pytest.mark.parametrize("explicit", [False, True])
def test_websocket_logging_and_telemetry_follow_the_application(
    capsys: pytest.CaptureFixture[str], explicit: bool
) -> None:
    with SpanCapture() as capture:
        telemetry = Telemetry(
            sdk=SdkProviders(tracer_provider=capture.provider),
            metrics=False,
            logs=False,
        )
        endpoint = WebSocket(
            "/ws",
            middleware=[telemetry.websocket_middleware()] if explicit else [],
        )
        tasks = Router(namespace="tasks", websocket=endpoint)

        @tasks.ws.method()
        async def create(title: str) -> str:
            logger.info("task.created")
            return title

        app = Application(
            features=[Feature(name="tasks", routers=[tasks])],
            name="tasks",
            integrations=[Logging(), telemetry],
        ).build(FastAPI())
        with (
            TestClient(app) as client,
            client.websocket_connect("/ws?token=secret") as socket,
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
        output = capsys.readouterr().err
        assert "secret" not in output and "private" not in output
        records = [json.loads(line) for line in output.splitlines()]
        created, request, connection = [r for r in records if "connection_id" in r]
        assert created["event"] == "task.created"
        assert request["event"] == "websocket.request"
        assert request["operation"] == "tasks.create"
        assert connection["event"] == "websocket.connection"
        assert connection["operation"] is None
        assert request["outcome"] == "ok"
        assert connection["outcome"] in {"ok", "cancelled"}
        for record in (request, connection):
            assert record["method"] == "WEBSOCKET"
            assert "status" not in record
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


class Ping(BaseModel):
    value: int


def test_websocket_routes_carry_the_composition_prefix(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with SpanCapture() as capture:
        tracing = Telemetry(
            sdk=SdkProviders(tracer_provider=capture.provider), metrics=False
        ).websocket_middleware(connection_spans=True)
        tasks = Router(
            namespace="tasks",
            websocket=WebSocket("/ws/{tenant}", middleware=[tracing]),
        )

        @tasks.ws.method()
        async def ping() -> str:
            return "pong"

        router = Router(prefix="/media", namespace="media", include=[tasks])

        @router.stream(
            "/frames", media_type="application/octet-stream", middleware=[tracing]
        )
        async def frames() -> AsyncIterator[bytes]:
            yield b"frame"

        @router.socket("/echo", middleware=[tracing])
        async def echo(message: Ping) -> Ping:
            return message

        app = Application(
            prefix="/api/v1",
            features=[Feature(name="media", routers=[router])],
            name="media",
            integrations=[Logging()],
        ).build(FastAPI())
        with TestClient(app) as client:
            with client.websocket_connect("/api/v1/media/ws/acme") as socket:
                socket.send_json(
                    {"jsonrpc": "2.0", "id": 1, "method": "media.tasks.ping"}
                )
                assert socket.receive_json()["result"] == "pong"
            with client.websocket_connect("/api/v1/media/frames") as socket:
                assert socket.receive_bytes() == b"frame"
            with client.websocket_connect("/api/v1/media/echo") as socket:
                socket.send_json({"value": 1})
                assert socket.receive_json() == {"value": 1}
        routes = {
            "/api/v1/media/ws/{tenant}",
            "/api/v1/media/frames",
            "/api/v1/media/echo",
        }
        records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
        assert {
            record["route"]
            for record in records
            if record["event"].startswith("websocket.")
        } == routes
        assert {
            record["route"]: record["operation"]
            for record in records
            if record["event"] == "websocket.connection"
        } == {
            "/api/v1/media/ws/{tenant}": None,
            "/api/v1/media/frames": "media.frames",
            "/api/v1/media/echo": "media.echo",
        }
        spans = capture.spans
        assert {span.attributes["canon.websocket.route"] for span in spans} == routes
        assert {span.name for span in spans if span.name.startswith("WS ")} == {
            f"WS {route}" for route in routes
        }


def test_excluded_websocket_does_not_create_websocket_spans() -> None:
    tasks = Router(namespace="tasks")

    @tasks.ws.method()
    async def ping() -> str:
        return "pong"

    with SpanCapture() as capture:
        telemetry = Telemetry(
            sdk=SdkProviders(tracer_provider=capture.provider),
            exclude=lambda scope: scope["type"] == "websocket",
        )
        app = Application(
            features=[Feature(name="tasks", routers=[tasks])],
            integrations=[telemetry],
        ).build(FastAPI())
        with TestClient(app) as client, client.websocket_connect("/ws") as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "tasks.ping"})
            assert socket.receive_json()["result"] == "pong"
        assert all(span.name != "tasks.ping" for span in capture.spans)


def test_console_omits_schema_version_and_trims_event_line_endings(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with Logging(format="console", fields={"schema_version": 3}).activate("demo"):
        logger.info("tasks.listed", count=0)
        logging.getLogger("example.asgi").error("Exception in ASGI application\r\n")
    listed, failed = capsys.readouterr().err.splitlines()
    assert "schema_version" not in listed and "count=0" in listed
    assert failed.endswith("Exception in ASGI application")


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
        level="DEBUG",
        format="console",
        overrides={"storage": "INFO", "uvicorn.access": "INFO"},
    )
    with TestClient(
        Application(name="demo", integrations=[config]).build(app)
    ) as client:
        response = client.get("/items/17")
    lines = capsys.readouterr().err.splitlines()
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
    async def health(*, fail: bool = False) -> None:
        if fail:
            raise RuntimeError("private failure")

    config = Logging(
        level="WARNING",
        overrides={"fastapi_canon.access": "INFO"},
        requests=RequestLogging(exclude_success=["/health"]),
    )
    composition = Application(
        name="demo",
        integrations=[config],
    )
    with TestClient(composition.build(app), raise_server_exceptions=False) as client:
        ok = client.get("/health")
        failed = client.get("/health?fail=true")
    assert ok.status_code == 200 and ok.headers["x-request-id"]
    record = json.loads(capsys.readouterr().err)
    assert record["level"] == "warning" and record["status"] == 500
    assert record["outcome"] == "error" and "exception" not in record
    assert record["problem_code"] == "internal_error"
    assert record["request_id"] == failed.headers["x-request-id"]


@pytest.mark.parametrize(
    ("slow_ms", "levels"),
    [
        pytest.param(None, ["debug", "debug", "warning", "critical"], id="fast"),
        pytest.param(0.000001, ["error", "error", "error", "critical"], id="slow"),
    ],
)
def test_access_levels_follow_status_and_keep_the_more_severe_error(
    capsys: pytest.CaptureFixture[str], slow_ms: float | None, levels: list[str]
) -> None:
    app = FastAPI()

    @app.get("/status/{status}")
    async def report(status: int) -> Response:
        return Response(status_code=status)

    requests = RequestLogging(
        completed="DEBUG",
        client_error="WARNING",
        server_error="CRITICAL",
        slow="ERROR",
        slow_ms=slow_ms,
    )
    logs = Logging(overrides={"fastapi_canon.access": "DEBUG"}, requests=requests)
    with TestClient(Application(name="api", integrations=[logs]).build(app)) as client:
        for status in (204, 302, 404, 503):
            assert client.get(f"/status/{status}").status_code == status
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [record["level"] for record in records] == levels
    assert [record["outcome"] for record in records] == ["ok", "ok", "error", "error"]


@pytest.mark.parametrize(("status", "level"), [(204, "warning"), (503, "error")])
def test_slow_requests_are_logged_even_for_excluded_routes(
    capsys: pytest.CaptureFixture[str], status: int, level: str
) -> None:
    app = FastAPI()

    @app.get("/readiness")
    async def readiness() -> Response:
        await asyncio.sleep(0.04)
        return Response(status_code=status)

    requests = RequestLogging(exclude_success=[readiness], slow_ms=1)
    config = Logging(requests=requests)
    with TestClient(
        Application(name="demo", integrations=[config]).build(app)
    ) as client:
        assert client.get("/readiness").status_code == status
    record = json.loads(capsys.readouterr().err)
    assert record["status"] == status
    assert record["duration_ms"] >= 1 and record["level"] == level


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
    composition = Application(
        features=[Feature(name="demo")],
        name="demo",
        integrations=[Logging(overrides={"example.client": "DEBUG"})],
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

        other = Application(
            name="other",
            integrations=[Logging(), Cleanup()],
        )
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
        json.loads(line)["event"] for line in capsys.readouterr().err.splitlines()
    ] == [
        "connected",
        "still.active",
    ]


def test_concurrent_services_report_both_names() -> None:
    logs = Logging()
    with (
        logs.activate("backend"),
        pytest.raises(FeatureConfigurationError, match=r"backend.*browser"),
        logs.activate("browser"),
    ):
        pytest.fail("A process can only log as one service at a time")


def test_concurrent_configurations_identify_the_active_service() -> None:
    with (
        Logging().activate("backend"),
        pytest.raises(FeatureConfigurationError, match=r"backend.*different.*settings"),
        Logging(format="console").activate("backend"),
    ):
        pytest.fail("A service can only use one logging configuration at a time")


def test_prebuilt_apps_use_their_own_logging_during_sequential_lifespans(
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = logging.getLogger()
    original = tuple(root.handlers), structlog.get_config()
    console = Application(name="demo", integrations=[Logging(format="console")]).build(
        FastAPI()
    )
    production = Application(name="demo", integrations=[Logging(format="json")]).build(
        FastAPI()
    )
    assert (tuple(root.handlers), structlog.get_config()) == original

    with TestClient(console):
        logger.info("development.ready")
    output = capsys.readouterr().err
    assert "development.ready" in output and not output.startswith("{")
    assert (tuple(root.handlers), structlog.get_config()) == original

    with TestClient(production):
        logger.info("production.ready")
    record = json.loads(capsys.readouterr().err)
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
    Application(name="demo", integrations=[Logging()]).build(app)
    with pytest.raises(RuntimeError, match="unavailable"), TestClient(app):
        pytest.fail("Startup must fail")
    assert json.loads(capsys.readouterr().err)["event"] == "starting"
    assert (tuple(root.handlers), structlog.get_config()) == original


def test_failed_build_restores_logging() -> None:
    previous = structlog.get_config()
    app = FastAPI()
    with TestClient(app) as client:
        assert client.get("/").status_code == 404
        with pytest.raises(FeatureConfigurationError, match="before the app starts"):
            Application(name="late", integrations=[Logging()]).build(app)
    assert structlog.get_config() == previous


async def test_standalone_container_logs_exceptions_in_one_json_record(
    capsys: pytest.CaptureFixture[str],
) -> None:
    composition = Application(name="jobs", integrations=[Logging()])
    async with asyncio.timeout(5), composition.container():
        try:
            raise RuntimeError("job failed")
        except RuntimeError:
            logger.exception("job.failed", attempt=2)
    record = json.loads(capsys.readouterr().err)
    assert record["event"] == "job.failed" and record["attempt"] == 2
    assert record["level"] == "error" and record["service"] == "jobs"
    assert "RuntimeError: job failed" in record["exception"]
    assert "request_id" not in record


async def test_requests_neither_inherit_nor_leak_context(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = FastAPI()

    @app.get("/jobs/{job}")
    async def read(job: str) -> None:
        logger.info("job.read")
        bind_contextvars(job=job)

    Application(name="demo", integrations=[Logging()]).build(app)
    transport = httpx.ASGITransport(app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        with bound_contextvars(stale_job="old", request_id="outer"):
            await client.get("/jobs/first")
            await client.get("/jobs/second")
            assert get_contextvars() == {"stale_job": "old", "request_id": "outer"}
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert all("stale_job" not in record for record in records)
    assert [record.get("job") for record in records] == [None, "first", None, "second"]
    first, first_access, second, second_access = [r["request_id"] for r in records]
    assert first == first_access != second == second_access
    assert "outer" not in (first, second)


async def test_websockets_do_not_inherit_context(
    capsys: pytest.CaptureFixture[str],
) -> None:
    tasks = Router(namespace="tasks")

    @tasks.ws.method()
    async def ping() -> str:
        logger.info("pinged")
        return "pong"

    app = Application(
        features=[Feature(name="tasks", routers=[tasks])],
        name="tasks",
        integrations=[Logging()],
    ).build(FastAPI())
    with (
        bound_contextvars(stale_job="old"),
        TestClient(app) as client,
        client.websocket_connect("/ws") as socket,
    ):
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "tasks.ping"})
        assert socket.receive_json()["result"] == "pong"
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    correlated = [record for record in records if "connection_id" in record]
    assert [record["event"] for record in correlated] == [
        "pinged",
        "websocket.request",
        "websocket.connection",
    ]
    assert all("stale_job" not in record for record in correlated)


@pytest.fixture
def foreign_handler() -> Iterator[logging.StreamHandler[StringIO]]:
    handler = logging.StreamHandler(StringIO())
    vendor = logging.getLogger("vendor.sdk")
    vendor.propagate = False
    for target in (logging.getLogger(), vendor):
        target.addHandler(handler)
    yield handler
    vendor.propagate = True
    for target in (logging.getLogger(), vendor):
        target.removeHandler(handler)


def test_exclusive_output_detaches_other_handlers_until_exit(
    capsys: pytest.CaptureFixture[str],
    foreign_handler: logging.StreamHandler[StringIO],
) -> None:
    root = logging.getLogger()
    vendor = logging.getLogger("vendor.sdk")
    attached = [tuple(target.handlers) for target in (root, vendor)]
    with Logging(exclusive=True).activate("cli"):
        vendor.warning("Bearer provider-secret")
        logger.info("cli.started")
    assert [tuple(target.handlers) for target in (root, vendor)] == attached
    assert not vendor.propagate
    assert foreign_handler.stream.getvalue() == ""
    vendor.warning("restored")
    assert foreign_handler.stream.getvalue() == "restored\n"
    events = [
        json.loads(line)["event"] for line in capsys.readouterr().err.splitlines()
    ]
    assert events == ["Bearer [REDACTED]", "cli.started"]


def test_off_silences_a_logger_and_its_children(
    capsys: pytest.CaptureFixture[str],
) -> None:
    logs = Logging(overrides={"aiohttp.access": "OFF", "aiohttp.access.audit": "INFO"})
    with logs.activate("cli"):
        logging.getLogger("aiohttp.access").critical("GET /raw/secret")
        logging.getLogger("aiohttp.access.server").critical("GET /raw/secret")
        logging.getLogger("aiohttp.access.audit").info("audited")
        logging.getLogger("aiohttp.server").warning("slow")
    events = [
        json.loads(line)["event"] for line in capsys.readouterr().err.splitlines()
    ]
    assert events == ["audited", "slow"]


def test_exclude_success_matches_the_path_without_a_route_template(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = FastAPI()
    app.mount("/ops", PlainTextResponse("ok"))
    requests = RequestLogging(exclude_success=["/ops/healthz", "/absent"])
    logs = Logging(requests=requests)
    with TestClient(Application(name="demo", integrations=[logs]).build(app)) as client:
        statuses = [
            client.get(path).status_code
            for path in ("/ops/healthz", "/ops/status", "/absent")
        ]
    assert statuses == [200, 200, 404]
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [(record["route"], record["status"]) for record in records] == [
        (None, 200),
        (None, 404),
    ]


def test_uuids_are_readable_and_unseparated_api_keys_are_masked(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_id = UUID(int=7)
    with Logging().activate("cli"):
        logger.info("run", run_id=run_id, apiKey="hidden", url="/v1?apikey=hidden")
    output = capsys.readouterr().err
    assert "hidden" not in output
    assert json.loads(output)["run_id"] == str(run_id)


def test_bearer_tokens_are_masked_after_an_escaped_line_break(
    capsys: pytest.CaptureFixture[str],
) -> None:
    text = "failed\nBearer hidden"
    with Logging().activate("cli"):
        logger.info("call", error=repr(text), body=json.dumps({"detail": text}))
    output = capsys.readouterr().err
    assert "hidden" not in output and output.count("Bearer [REDACTED]") == 2


def test_endpoint_reference_selects_one_method_with_nested_prefixes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    child = Router(prefix="/health")

    @child.get("/check")
    async def probe(*, fail: bool = False) -> None:
        if fail:
            raise RuntimeError("unavailable")

    @child.post("/check")
    async def update() -> None:
        pass

    parent = Router(prefix="/ops")
    parent.include_router(child)
    config = Logging(requests=RequestLogging(exclude_success=[probe]))
    app = Application(
        name="demo",
        prefix="/v1",
        integrations=[config],
        features=[Feature(name="operations", routers=[parent])],
    ).build(FastAPI())
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/v1/ops/health/check").status_code == 200
        assert client.post("/v1/ops/health/check").status_code == 200
        assert client.get("/v1/ops/health/check?fail=true").status_code == 500
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [(item["method"], item["status"]) for item in records] == [
        ("POST", 200),
        ("GET", 500),
    ]


def test_worker_probe_reference_filters_only_successful_requests(
    capsys: pytest.CaptureFixture[str],
) -> None:
    probes = Router(prefix="/ops")

    @probes.get("/ready")
    async def ready(status: int = 204) -> Response:
        return Response(status_code=status)

    worker = Worker(
        "queue",
        routers=[probes],
        integrations=[Logging(requests=RequestLogging(exclude_success=[ready]))],
    )
    assert not worker.check().has_errors
    with TestClient(worker.build()) as client:
        assert client.get("/ops/ready").status_code == 204
        assert client.get("/ops/ready?status=302").status_code == 302
        assert client.get("/ops/ready?status=503").status_code == 503
    redirect, failure = map(json.loads, capsys.readouterr().err.splitlines())
    assert redirect["route"] == failure["route"] == "/ops/ready"
    assert redirect["level"] == "info" and failure["level"] == "error"
    assert redirect["status"] == 302
    assert failure["status"] == 503 and failure["outcome"] == "error"


def test_connection_reference_keeps_individual_requests(
    capsys: pytest.CaptureFixture[str],
) -> None:
    endpoint = WebSocket("/channel")
    tasks = Router(prefix="/tasks", namespace="tasks", websocket=endpoint)

    @tasks.ws.method()
    async def ping() -> str:
        return "ok"

    app = Application(
        name="demo",
        prefix="/v1",
        features=[Feature(name="tasks", routers=[tasks])],
        integrations=[Logging(requests=RequestLogging(exclude_success=[endpoint]))],
    ).build(FastAPI())
    with (
        TestClient(app) as client,
        client.websocket_connect("/v1/tasks/channel") as socket,
    ):
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "tasks.ping"})
        assert socket.receive_json()["result"] == "ok"
        socket.close()
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert records[0]["event"] == "websocket.request"
    assert records[0]["route"] == "/v1/tasks/channel"
    assert all(record["outcome"] == "cancelled" for record in records[1:])


@pytest.mark.parametrize("count", [0, 2])
def test_log_references_must_match_one_operation(count: int) -> None:
    async def probe() -> None:
        pass

    router = Router()
    for number in range(count):
        router.get(f"/{number}", operation_id=f"check_{number}")(probe)
    composition = Application(
        name="demo",
        features=[Feature(name="health", routers=[router])],
        integrations=[Logging(requests=RequestLogging(exclude_success=[probe]))],
    )
    issues = composition.check(FastAPI()).issues
    assert any(
        item.code == "canon.logging.E001" and f"matches {count}" in item.message
        for item in issues
    )
