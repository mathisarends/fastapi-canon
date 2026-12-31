import json
import logging
import multiprocessing
import re
from contextlib import redirect_stderr
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from fastapi_canon import Application, Service
from fastapi_canon.integrations.logging import (
    Logging,
    Redaction,
    UvicornConfig,
    register_secrets,
    uvicorn_config,
)


def test_uvicorn_worker_formats_lifecycle_once_and_hides_raw_paths(
    tmp_path: Path,
) -> None:
    service = Service(name="api")
    logs = Logging(
        stream="stderr",
        fields={"schema_version": 1},
        redaction=Redaction(patterns=[re.compile("provider-secret")]),
    )
    parent = service.instance_id
    path = tmp_path / "server.log"
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        worker = pool.apply_async(_serve, (uvicorn_config(logs, service=service), path))
        worker.get(timeout=60)
    output = path.read_text(encoding="utf-8")
    assert "secret" not in output
    records = [json.loads(line) for line in output.splitlines()]
    assert [record["event"] for record in records] == [
        "starting",
        "WebSocket handshake",
        "http.request.completed",
        "stopping [REDACTED] [REDACTED]",
    ]
    assert {record["service"] for record in records} == {"api"}
    assert {record["schema_version"] for record in records} == {1}
    assert {record["service_instance_id"] for record in records} == {
        records[0]["service_instance_id"]
    }
    assert records[0]["service_instance_id"] != parent


def _serve(config: UvicornConfig, path: Path) -> None:
    logs = Logging(stream="stderr", fields={"schema_version": 1})
    app = Application(service="api", integrations=[logs]).build(FastAPI())
    with path.open("w", encoding="utf-8") as file, redirect_stderr(file):
        uvicorn.Config(app, log_config=config)
        server = logging.getLogger("uvicorn.error")
        server.info("starting")
        with TestClient(app) as client:
            register_secrets(SecretStr("worker-secret"))
            server.info(
                '%s - "WebSocket %s" [accepted]',
                "client",
                "/ws/path-secret?token=secret",
            )
            logging.getLogger("uvicorn.access").info("/raw/secret")
            client.get("/absent")
        server.info("stopping %s %s", "provider-secret", "worker-secret")
