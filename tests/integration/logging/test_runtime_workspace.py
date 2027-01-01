import json
import logging
import re
import subprocess
import sys
from textwrap import dedent
from threading import Event

import pytest
import structlog
from fastapi import FastAPI, Response, WebSocket
from fastapi.testclient import TestClient
from pydantic import SecretStr
from starlette.types import ASGIApp, Receive, Scope, Send

from fastapi_canon import Application, Background, Feature, Router, Service, Worker
from fastapi_canon.integrations.logging import Logging, Redaction, RequestLogging
from tests.fixtures.logging_workspace.api import app as orders_api


def test_api_and_worker_use_the_same_packages_in_separate_processes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with TestClient(orders_api) as client:
        response = client.post("/total", json=[100, 250])
    assert response.json() == 350
    prices, order, access = map(json.loads, capsys.readouterr().err.splitlines())
    assert prices["request_id"] == order["request_id"] == access["request_id"]
    assert order["service"] == "orders-api"
    worker = subprocess.run(
        [sys.executable, "-m", "tests.fixtures.logging_workspace.worker"],
        input="100 250\n120\n",
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert worker.stdout.splitlines() == ["350", "120"]
    first, summary, second, last = map(json.loads, worker.stderr.splitlines())
    assert first["items"] == prices["items"] == 2
    assert first["logger"] == prices["logger"]
    assert summary["logger"] == order["logger"]
    assert first["run_id"] == summary["run_id"] == 1
    assert second["run_id"] == last["run_id"] == 2
    assert summary["service"] == "orders-worker" and "request_id" not in summary
    assert summary["service_instance_id"] != order["service_instance_id"]


def test_api_worker_and_command_share_redaction_without_sharing_context(
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets: set[SecretStr] = set()
    logs = Logging(
        exclusive=True,
        redaction=Redaction(
            secret_source=lambda: frozenset(secrets),
            patterns=[re.compile(r"provider_[a-z]+")],
        ),
    )
    app = FastAPI()
    jobs = Background()
    polled = Event()
    logger = structlog.stdlib.get_logger("orders")

    @app.get("/orders")
    async def orders() -> Response:
        secrets.add(SecretStr("private/value"))
        logger.info("orders.unavailable", detail="private%2Fvalue")
        return Response(status_code=503)

    @jobs.every(seconds=60)
    async def poll() -> None:
        logging.getLogger("gateway").warning("retry %s", "provider_private")
        polled.set()

    with TestClient(Application(name="api", integrations=[logs]).build(app)) as client:
        response = client.get("/orders")
    with TestClient(Worker("worker", background=[jobs], integrations=[logs]).build()):
        assert polled.wait(timeout=3)
    with logs.activate("cli"):
        logger.info("orders.retried", detail="private/value")

    output = capsys.readouterr().err
    assert "private" not in output
    order, access, retry, job, cli = map(json.loads, output.splitlines())
    assert order["service"] == access["service"] == "api"
    assert (
        order["request_id"] == access["request_id"] == response.headers["X-Request-ID"]
    )
    assert access["status"] == 503 and access["level"] == "error"
    assert retry["service"] == job["service"] == "worker"
    assert retry["job_id"] == job["job_id"] and "request_id" not in retry
    assert retry["event"] == "retry [REDACTED]"
    assert job["event"] == "job.completed" and job["level"] == "info"
    assert cli["service"] == "cli" and "job_id" not in cli and "request_id" not in cli
    assert order["detail"] == cli["detail"] == "[REDACTED]"


def test_standalone_worker_without_web_or_telemetry_imports() -> None:
    program = dedent("""
        import logging
        import sys
        import structlog
        from fastapi_canon.integrations.logging import Logging
        from fastapi_canon.integrations.logging import log_context

        sys.modules["opentelemetry"] = None
        logger = structlog.stdlib.get_logger("orders.worker")
        with Logging(overrides={"gateway": "INFO"}).activate("orders-worker"):
            with log_context(run_id="first"):
                logger.info("order.started")
                logging.getLogger("gateway.client").info("order.sent")
            logger.info("queue.idle")
        assert not {"fastapi", "starlette", "dishka", "uvicorn",
                    "fastapi_canon.composition"} & sys.modules.keys()
    """)
    result = subprocess.run(
        [sys.executable, "-I", "-c", program],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert result.stdout == ""
    started, sent, idle = map(json.loads, result.stderr.splitlines())
    assert started["run_id"] == sent["run_id"] == "first"
    assert "run_id" not in idle
    assert {r["service"] for r in (started, sent, idle)} == {"orders-worker"}
    assert "trace_id" not in started


def test_packages_share_the_request_and_keep_their_logger_names(
    capsys: pytest.CaptureFixture[str],
) -> None:
    logs = Logging(
        level="DEBUG",
        overrides={"gateway": "INFO", "gateway.wire": "OFF"},
        include_extra=["attempt"],
    )
    service = Service(name="api", environment="test", version="local")
    app = FastAPI()
    gateway = logging.getLogger("gateway.client")
    previous = gateway.getEffectiveLevel()

    @app.get("/orders/{order_id}", operation_id="orders.read")
    async def read(order_id: int) -> int:
        structlog.stdlib.get_logger("api.routes").info("order.requested")
        structlog.stdlib.get_logger("orders.repository").debug("order.loaded")
        gateway.debug("private")
        gateway.info("gateway.read", extra={"attempt": 2, "payload": "private"})
        logging.getLogger("gateway.wire").error("private")
        logging.getLogger("gateway_vendor").info("private")
        return order_id

    with TestClient(
        Application(
            name=service.name,
            version=service.version,
            environment=service.environment,
            integrations=[logs],
        ).build(app)
    ) as client:
        response = client.get("/orders/123?query=private")
    assert gateway.getEffectiveLevel() == previous
    output = capsys.readouterr()
    assert output.out == "" and "private" not in output.err
    records = [json.loads(line) for line in output.err.splitlines()]
    assert [r["logger"] for r in records] == [
        "api.routes",
        "orders.repository",
        "gateway.client",
        "fastapi_canon.access",
    ]
    assert records[2]["attempt"] == 2
    assert records[-1]["route"] == "/orders/{order_id}"
    for record in records:
        assert record["schema_version"] == 1
        assert record["service_instance_id"] == service.instance_id
        assert record["request_id"] == response.headers["X-Request-ID"]


def test_standalone_command_can_still_write_logs_to_stdout(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with Logging(stream="stdout").activate("command"):
        structlog.stdlib.get_logger(__name__).info("command.finished")
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out)["event"] == "command.finished"


def test_websocket_middleware_and_routes_share_one_id_per_connection(
    capsys: pytest.CaptureFixture[str],
) -> None:
    logger = structlog.stdlib.get_logger(__name__)
    router = Router(namespace="orders")

    class ObserveConnections:
        def __init__(self, app: ASGIApp) -> None:
            self.app = app

        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            if scope["type"] == "websocket":
                logger.info("socket.opened")
            await self.app(scope, receive, send)

    @router.ws.method()
    async def count() -> int:
        logger.info("orders.counted")
        return 0

    async def chat(websocket: WebSocket) -> None:
        await websocket.accept()
        logger.info("chat.opened")
        await websocket.close()

    app = FastAPI()
    app.add_middleware(ObserveConnections)
    app.add_api_websocket_route("/chat", chat)
    Application(
        name="api",
        features=[Feature(name="orders", routers=[router])],
        integrations=[Logging()],
    ).build(app)
    with TestClient(app) as client:
        with client.websocket_connect("/chat") as chat_socket:
            assert chat_socket.receive()["type"] == "websocket.close"
        with client.websocket_connect("/ws") as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "orders.count"})
            assert socket.receive_json()["result"] == 0
    opened, chat_log, rpc, counted, request, closed = map(
        json.loads, capsys.readouterr().err.splitlines()
    )
    assert opened["connection_id"] == chat_log["connection_id"] != rpc["connection_id"]
    assert all(
        record["connection_id"] == rpc["connection_id"]
        for record in (counted, request, closed)
    )
    assert counted["request_id"] == request["request_id"]
    assert all("request_id" not in record for record in (opened, chat_log, rpc, closed))


def test_disabled_access_records_keep_request_and_connection_context(
    capsys: pytest.CaptureFixture[str],
) -> None:
    router = Router(namespace="orders")
    logger = structlog.stdlib.get_logger(__name__)

    @router.get("/orders")
    async def orders() -> list[str]:
        logger.info("orders.listed")
        return []

    @router.ws.method()
    async def count() -> int:
        logger.info("orders.counted")
        return 0

    app = Application(
        name="api",
        features=[Feature(name="orders", routers=[router])],
        integrations=[Logging(requests=RequestLogging(enabled=False))],
    ).build(FastAPI())
    with TestClient(app) as client:
        response = client.get("/orders")
        with client.websocket_connect("/ws") as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "orders.count"})
            assert socket.receive_json()["result"] == 0
    http, ws = map(json.loads, capsys.readouterr().err.splitlines())
    assert http["event"] == "orders.listed"
    assert http["request_id"] == response.headers["X-Request-ID"]
    assert ws["event"] == "orders.counted" and ws["connection_id"]
    assert ws["request_id"] != http["request_id"]
