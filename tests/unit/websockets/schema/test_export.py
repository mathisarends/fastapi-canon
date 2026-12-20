import json

import pytest
from fastapi import FastAPI
from fastapi_canon import APIRouter
from fastapi_canon.websockets import ServerVariable, WebSocket
from fastapi_canon.websockets.schema.export import (
    ProtocolReferenceError,
    load_contract_source,
    load_protocol,
    render_contract,
)
from tests.unit.websockets.test_contract import contract

REFERENCE = "tests.unit.websockets.test_contract:contract"
APP_REFERENCE = "tests.unit.websockets.schema.test_export:app"

health = WebSocket("/rpc", default_namespace="health")


@health.method()
async def ping() -> str:
    return "pong"


router = APIRouter(prefix="/api")
router.include_websocket(health)
app = FastAPI(title="Health")
app.include_router(router)


def test_contract_reference_resolves() -> None:
    assert load_contract_source(REFERENCE) is contract
    assert load_protocol(REFERENCE) is contract.protocol


def test_application_reference_exports_its_mounted_endpoints() -> None:
    exported = load_contract_source(
        APP_REFERENCE,
        base_url="wss://{host}",
        variables={"host": ServerVariable(default="localhost")},
    )
    document = json.loads(render_contract(exported))
    assert [method["name"] for method in document["methods"]] == ["health.ping"]
    assert document["servers"][0]["url"] == "wss://{host}/api/rpc"
    assert document["servers"][0]["variables"]["host"]["default"] == "localhost"


def test_server_options_require_an_application_reference() -> None:
    with pytest.raises(ProtocolReferenceError, match="FastAPI application"):
        load_contract_source(REFERENCE, base_url="wss://example.com")


@pytest.mark.parametrize(
    ("reference", "actual_type"),
    [
        ("tests.unit.websockets.test_contract:channel", "WebSocketChannel"),
        ("tests.unit.websockets.test_contract:service", "RpcDefinition"),
        (f"{__name__}:health", "WebSocket"),
    ],
)
def test_unmounted_contract_references_are_rejected(
    reference: str, actual_type: str
) -> None:
    with pytest.raises(ProtocolReferenceError, match=actual_type):
        load_contract_source(reference)


def test_contract_is_rendered_as_json() -> None:
    document = json.loads(render_contract(contract))
    assert document["info"]["title"] == "Control API"
    assert document["servers"][0]["name"] == "rpc"
