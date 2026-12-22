from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi_canon import Error
from fastapi_canon.websockets import (
    ServerVariable,
    WebSocketNamespace,
)
from fastapi_canon.websockets.definition import RpcDefinition
from fastapi_canon.websockets.openrpc import render_openrpc
from fastapi_canon.websockets.schema import render_contract

from tests.fixtures.contracts import contract_of
from tests.fixtures.websockets import CamelModel


class Missing(CamelModel):
    resource_id: str


class MissingError(Exception):
    def __init__(self, resource_id: str) -> None:
        super().__init__(resource_id)
        self.resource_id = resource_id


def _missing(error: MissingError) -> Missing:
    return Missing(resource_id=error.resource_id)


MISSING = Error(error=MissingError, status=404, code="missing", extensions=_missing)


channel = WebSocketNamespace("control")


@channel.method(raises=[MISSING])
async def ping() -> None: ...


@channel.stream(content_type="image/jpeg")
async def frames() -> AsyncIterator[bytes]:
    yield b"frame"


service = RpcDefinition(version=2)
service.socket(
    "/projects/{project_id}/rpc", namespaces=(channel,), subprotocol="rpc.v2"
)
service.stream("/projects/{project_id}/frames", frames)
contract = contract_of(
    service,
    title="Control API",
    base_url="wss://api.example.com",
    variables={"project_id": ServerVariable(default="demo")},
)


def test_contract_derives_servers_and_streams() -> None:
    document = render_openrpc(
        contract.protocol,
        title=contract.title,
        servers=contract.servers,
        binary_streams=contract.binary_streams,
    )
    assert document["info"]["version"] == "2.0.0"
    assert document["servers"][0]["url"].endswith("/projects/{project_id}/rpc")
    assert document["x-canon-binary-streams"][0]["name"] == "control.frames"
    error = document["methods"][0]["errors"][0]
    assert error["x-canon-code"] == "missing"
    assert error["x-canon-problem-type"] == "urn:fastapi-canon:problem/missing"
    schema = error["x-canon-problem-schema"]["$ref"].rpartition("/")[2]
    assert schema == MISSING.effective_schema_name
    assert "resourceId" in document["components"]["schemas"][schema]["properties"]


def test_render_contract_uses_service_contract() -> None:
    text = render_contract(contract)
    assert text == contract.to_json()
    assert '"x-canon-code": "missing"' in text


def test_contract_write_uses_canonical_json(tmp_path: Path) -> None:
    path = tmp_path / "control.openrpc.json"
    contract.write(path)
    assert path.read_bytes() == contract.to_json().encode("utf-8")


def test_http_base_url_is_converted_and_contract_renders_itself() -> None:
    http_contract = contract_of(
        service,
        title="Steuerung für Geräte",
        base_url="https://api.example.com",
        variables={"project_id": ServerVariable(default="demo")},
    )

    document = http_contract.to_openrpc()

    assert document["info"]["title"] == "Steuerung für Geräte"
    assert document["servers"][0]["url"].startswith("wss://")
    assert document["x-canon-binary-streams"][0]["name"] == "control.frames"
    assert "Steuerung für Geräte" in render_contract(http_contract)
    assert "\\u00fc" not in render_contract(http_contract)


def test_unused_variable_is_rejected() -> None:
    with pytest.raises(Exception, match="not present"):
        contract_of(
            service,
            title="Control API",
            base_url="wss://api.example.com",
            variables={"unused": ServerVariable(default="x")},
        )
