import pytest

from fastapi_canon import WebSocket
from fastapi_canon.websockets.errors import ProtocolDefinitionError


@pytest.mark.parametrize("path", ["relative", "/ws?token", "/{id}/{id}", "/{id}}"])
def test_endpoint_rejects_invalid_paths_at_declaration(path: str) -> None:
    with pytest.raises(ProtocolDefinitionError, match="path"):
        WebSocket(path)


@pytest.mark.parametrize("option", ["namespace", "namespaces", "connection"])
def test_websocket_rejects_unknown_options(option: str) -> None:
    with pytest.raises(
        ProtocolDefinitionError, match=f"Unexpected WebSocket option '{option}'"
    ):
        WebSocket("/ws", **{option: "tasks"})


def test_websocket_session_is_a_bool() -> None:
    with pytest.raises(ProtocolDefinitionError, match="session must be a bool"):
        WebSocket("/ws", session="tasks")
