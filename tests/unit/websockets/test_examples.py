import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fastapi_canon import export_contracts
from tests.fixtures.socket_apps import basic, features, message_streams, schemas


def test_method_injects_the_greeting_service() -> None:
    with TestClient(basic.app) as client, client.websocket_connect("/ws") as socket:
        socket.send_json(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "greeting.say",
                "params": {"name": "World"},
            }
        )
        assert socket.receive_json() == {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"text": "Hello, World!"},
        }


def test_router_namespaces_distinguish_methods() -> None:
    contract = export_contracts(features.app, kinds=("openrpc",)).openrpc
    assert contract is not None
    assert {method["name"] for method in contract["methods"]} == {
        "system.status",
        "account.profile",
    }


def test_stream_contract_includes_the_namespace() -> None:
    contract = export_contracts(message_streams.app, kinds=("openrpc",)).openrpc
    assert contract is not None
    assert [stream["name"] for stream in contract["x-canon-streams"]] == [
        "jobs.changed"
    ]


def test_search_contract_preserves_optional_parameter_defaults() -> None:
    contract = export_contracts(
        schemas.app, kinds=("openrpc",), base_url="ws://localhost:8000"
    ).openrpc
    assert contract is not None
    (method,) = contract["methods"]
    assert method["name"] == "search.run"
    assert method["servers"][0]["url"] == "ws://localhost:8000/ws"
    assert [param["required"] for param in method["params"]] == [True, True, False]
    assert method["params"][2]["schema"]["default"] == 10


_ROOT = Path(__file__).parents[3] / "tests/fixtures/socket_apps"
GENERATED = tuple(sorted(_ROOT.glob("*/fastapi-canon.toml")))


@pytest.mark.parametrize("config", GENERATED, ids=lambda path: path.parent.name)
def test_generated_clients_match_their_source(config: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "generate",
            "--config",
            str(config),
            "--check",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_generated_websocket_clients_pass_strict_mypy() -> None:
    roots = [str(config.parent / "python") for config in GENERATED]
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--strict",
            "--explicit-package-bases",
            *roots,
        ],
        cwd=_ROOT.parents[2],
        env={**os.environ, "MYPYPATH": os.pathsep.join(roots)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
