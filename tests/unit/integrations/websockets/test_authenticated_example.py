import time
from types import SimpleNamespace

import fastapi_canon.integrations.websockets.connection as connection_module
import pytest
from examples.websockets.authenticated import Login, Sessions, create_app
from fastapi.testclient import TestClient
from fastapi_canon.integrations.websockets.adapters.fastapi import CanonWebSocketRouter
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect


@pytest.mark.parametrize(
    ("headers", "status"),
    [({}, 403), ({"origin": "https://app.example.test"}, 401)],
)
def test_authentication_rejects_before_accept(headers, status):
    with TestClient(create_app()) as client:
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect("/rpc", headers=headers),
        ):
            pass
        assert denied.value.status_code == status


def test_authenticated_calls_and_expiry(monkeypatch):
    timers = []

    def schedule(timestamp, callback):
        timers.append((timestamp, callback))
        return SimpleNamespace(cancel=lambda: None)

    # smelt: ignore-next[tests/private-access] -- fires expiry on demand
    monkeypatch.setattr(connection_module, "_schedule_expiry", schedule)
    expiry = (
        time.time() + 3600
    )  # smelt: ignore[tests/nondeterministic-data] -- logins expire by wall clock
    app = create_app()
    with TestClient(app) as client:
        sessions = client.portal.call(app.state.dishka_container.get, Sessions)
        login = Login("grace", expiry)
        sessions.values["short"] = login
        with client.websocket_connect(
            "/rpc",
            headers={"origin": "https://app.example.test", "cookie": "session=short"},
        ) as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "account.whoami"})
            assert socket.receive_json()["result"] == "grace"
            assert timers[-1][0] == login.expires_at
            client.portal.call(timers[-1][1])
            with pytest.raises(WebSocketDisconnect) as closed:
                socket.receive_json()
            assert closed.value.code == 1008
            assert closed.value.reason == "credentials_expired"


def test_router_requires_a_concrete_context_return_type():
    async def context():
        return object()

    with pytest.raises(TypeError, match="needs a concrete class"):
        CanonWebSocketRouter(context=context)
