from typing import Any

from fastapi_canon import export_contracts
from tests.fixtures.app_sdk_variables import app


def test_export_types_the_url_variables_of_every_websocket() -> None:
    document = export_contracts(app, kinds=["openrpc"]).documents["openrpc"]
    board, projects = document["servers"]
    (stream,) = document["x-canon-binary-streams"]
    (socket,) = document["x-canon-sockets"]

    assert _schemas(board) == {
        "baseUrl": {"type": "string"},
        "project_id": {"type": "integer"},
        "layout": {"$ref": "#/components/schemas/Layout"},
    }
    assert _schemas(projects) == {
        "baseUrl": {"type": "string"},
        "project_id": {"type": "integer"},
        "owner": {"type": "string", "format": "uuid"},
        "at": {"type": "string", "format": "date-time"},
    }
    assert _schemas(stream) == _schemas(socket)
    assert _schemas(socket) == {
        "baseUrl": {"type": "string"},
        "task_id": {"type": "integer"},
        "ratio": {"type": "number"},
        "owner": {"type": "string", "format": "uuid"},
        "day": {"type": "string", "format": "date"},
        "at": {"type": "string", "format": "date-time"},
        "mode": {"$ref": "#/components/schemas/Mode"},
        "size": {"type": "string", "enum": ["s", "l"]},
        "label": {"type": "string"},
    }
    assert {"Layout", "Mode"} <= document["components"]["schemas"].keys()


def _schemas(endpoint: dict[str, Any]) -> dict[str, Any]:
    return {name: item.get("schema") for name, item in endpoint["variables"].items()}
