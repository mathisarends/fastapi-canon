from typing import Literal

import pytest
from pydantic import BaseModel

from fastapi_canon.integrations.webrtc import IceServer


class LiveSession(BaseModel):
    ice_servers: tuple[IceServer, ...]


@pytest.mark.parametrize("mode", ["python", "json"])
def test_ice_server_omits_unset_credentials(mode: Literal["python", "json"]) -> None:
    session = LiveSession(
        ice_servers=(
            IceServer(urls="stun:stun.example.org"),
            IceServer(urls="turn:turn.example.org", username="42", credential="once"),
        )
    )

    assert list(session.model_dump(mode=mode)["ice_servers"]) == [
        {"urls": "stun:stun.example.org"},
        {"urls": "turn:turn.example.org", "username": "42", "credential": "once"},
    ]


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_ice_server_schema_marks_credentials_optional_not_nullable(
    mode: Literal["validation", "serialization"],
) -> None:
    schema = IceServer.model_json_schema(mode=mode)

    assert schema["required"] == ["urls"]
    assert schema["properties"]["username"] == {"title": "Username", "type": "string"}
    assert schema["properties"]["credential"] == {
        "title": "Credential",
        "type": "string",
    }
