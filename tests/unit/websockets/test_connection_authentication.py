import time

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from tests.fixtures.socket_apps.authenticated import Login, Sessions, create_app


@pytest.mark.parametrize(
    ("headers", "status"),
    [({}, 403), ({"origin": "https://app.example.test"}, 401)],
)
def test_authentication_rejects_before_accept(headers, status):
    with TestClient(create_app()) as client:
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect("/ws", headers=headers),
        ):
            pass
        assert denied.value.status_code == status


def test_authenticated_calls_and_expiry(expiry_clock):
    # smelt: ignore-next[tests/nondeterministic-data] -- logins expire by wall clock
    expiry = time.time() + 3600
    app = create_app()
    with TestClient(app) as client:
        sessions = client.portal.call(app.state.dishka_container.get, Sessions)
        login = Login("grace", expiry)
        sessions.values["short"] = login
        with client.websocket_connect(
            "/ws",
            headers={"origin": "https://app.example.test", "cookie": "session=short"},
        ) as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "account.whoami"})
            assert socket.receive_json()["result"] == "grace"
            timer = expiry_clock.get_nowait()
            assert timer.timestamp == login.expires_at
            client.portal.call(timer.callback)
            with pytest.raises(WebSocketDisconnect) as closed:
                socket.receive_json()
            assert closed.value.code == 1008
            assert closed.value.reason == "credentials_expired"
