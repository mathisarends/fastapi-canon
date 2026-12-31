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
