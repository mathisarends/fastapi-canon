from collections.abc import AsyncIterator

from fastapi_canon import Error, Router
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.groups import binary_stream
from fastapi_canon.websockets.openrpc import render_openrpc

from tests.fixtures.contracts import contract_of
from tests.fixtures.websocket_calls import group_of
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


router = Router(namespace="control")


@router.ws.method(raises=[MISSING])
async def ping() -> None: ...


@binary_stream(group_of(router), media_type="image/jpeg")
async def frames() -> AsyncIterator[bytes]:
    yield b"frame"


service = ServiceDefinition(version=2)
service.socket(
    "/projects/{project_id}/ws", groups=[group_of(router)], subprotocol="ws.v2"
)
service.stream("/projects/{project_id}/frames", frames)
contract = contract_of(
    service,
    title="Control API",
    base_url="wss://api.example.com",
)


def test_contract_derives_servers_and_streams() -> None:
    document = render_openrpc(
        contract.protocol,
        title=contract.title,
        connections=contract.connections,
        binary_streams=contract.binary_streams,
    )
    assert document["info"]["version"] == "2.0.0"
    assert document["servers"][0]["url"].endswith("/projects/{project_id}/ws")
    assert document["x-canon-binary-streams"][0]["name"] == "control.frames"
    error = document["methods"][0]["errors"][0]
    assert error["x-canon-code"] == "missing"
    assert error["x-canon-problem-type"] == "urn:fastapi-canon:problem/missing"
    schema = error["x-canon-problem-schema"]["$ref"].rpartition("/")[2]
    assert schema == MISSING.effective_schema_name
    assert "resourceId" in document["components"]["schemas"][schema]["properties"]


def test_http_base_url_is_converted_and_contract_renders_itself() -> None:
    http_contract = contract_of(
        service,
        title="Steuerung für Geräte",
        base_url="https://api.example.com",
    )

    document = http_contract.to_openrpc()

    assert document["info"]["title"] == "Steuerung für Geräte"
    server = document["servers"][0]
    assert server["url"] == "wss://api.example.com/projects/{project_id}/ws"
    assert server["variables"] == {
        "project_id": {"default": "{project_id}", "schema": {"type": "string"}}
    }
    assert document["x-canon-binary-streams"][0]["name"] == "control.frames"
