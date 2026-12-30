from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_canon import (
    Application,
    BearerToken,
    Feature,
    Inject,
    Router,
    WebSocket,
    authenticated,
    gate,
    permission,
)
from fastapi_canon.error import Unauthenticated
from fastapi_canon.errors import ConfigurationError


class LoginRequired(Exception):
    pass


class Action(StrEnum):
    READ = "read"
    DELETE = "delete"


@dataclass(frozen=True)
class Account:
    name: str


@dataclass(frozen=True)
class Membership:
    permissions: frozenset[Action]


@authenticated(denied=Unauthenticated(LoginRequired))
async def signed_in(token: Inject[BearerToken]) -> Account:
    if token.value != "example":
        raise LoginRequired
    return Account("ada")


@gate(requires=signed_in)
def member(user: Inject[Account]) -> Membership:
    return Membership(frozenset({Action.READ}) if user.name == "ada" else frozenset())


@permission(requires=member)
async def can(action: Action, membership: Inject[Membership]) -> bool:
    return action in membership.permissions


def _composition() -> Application:
    router = Router(websocket=WebSocket("/ws"))

    @router.get("/me", requires=can(Action.READ))
    async def me(user: Inject[Account]) -> str:
        return user.name

    @router.delete("/me", requires=can(Action.DELETE))
    async def delete() -> None:
        pass

    @router.ws.method(requires=can(Action.READ))
    async def read(user: Inject[Account]) -> str:
        return user.name

    return Application(features=[Feature(name="accounts", routers=[router])])


def test_bearer_and_permissions_share_http_and_call_contracts() -> None:
    app = _composition().build(FastAPI())
    operation = app.openapi()["paths"]["/me"]["get"]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert not operation.get("parameters")
    assert {"401", "403"} <= operation["responses"].keys()
    assert "example" not in repr(BearerToken("example"))
    with TestClient(app, headers={"Authorization": "Bearer example"}) as client:
        assert client.get("/me").json() == "ada"
        assert client.delete("/me?action=read").status_code == 403
        with client.websocket_connect("/ws") as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "read"})
            assert socket.receive_json()["result"] == "ada"


@pytest.mark.parametrize(
    "header", ["", "Basic abc", "Bearer", "Bearer x y", "Bearer wrong"]
)
def test_invalid_bearer_uses_declared_denial(header: str) -> None:
    with TestClient(
        _composition().build(FastAPI()), headers={"Authorization": header}
    ) as client:
        response = client.get("/me")
        assert response.status_code == 401
        assert response.json()["code"] == "login_required"
        with client.websocket_connect("/ws") as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "read"})
            assert (
                socket.receive_json()["error"]["data"]["problem"]["code"]
                == "login_required"
            )


def test_overrides_preserve_downstream_permissions() -> None:
    app = _composition().override(signed_in.returning(Account("ada"))).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/me").json() == "ada"
        assert client.delete("/me").status_code == 403
    assert can(Action.READ) is can(Action.READ)


def test_permission_needs_an_action_and_boolean_result() -> None:
    with pytest.raises(ConfigurationError, match="action"):

        @permission()
        def missing() -> bool:
            return True

    with pytest.raises(ConfigurationError, match="bool"):

        @permission()
        def typed(action: Action) -> Account:
            return Account(action.value)


def test_permission_expression_keeps_authentication_on_streams_and_calls() -> None:
    access = member & (can(Action.DELETE) | can(Action.READ))
    router = Router(websocket=WebSocket("/ws"))

    @router.sse.get("/events", requires=access)
    async def events(user: Inject[Account]) -> AsyncIterator[str]:
        yield user.name

    @router.ws.method(requires=access)
    async def read(user: Inject[Account]) -> str:
        return user.name

    app = Application(features=[Feature(name="projects", routers=[router])]).build(
        FastAPI()
    )
    operation = app.openapi()["paths"]["/events"]["get"]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert "parameters" not in operation
    with TestClient(app) as client:
        assert client.get("/events").status_code == 401
        client.headers.update({"Authorization": "Bearer example"})
        assert "ada" in client.get("/events").text
        with client.websocket_connect("/ws") as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "read"})
            assert socket.receive_json()["result"] == "ada"


def test_bearer_in_an_alternative_is_visible_to_clients() -> None:
    @gate()
    def denied() -> bool:
        return False

    router = Router()

    @router.get("/me", requires=signed_in | denied)
    async def me() -> str:
        return "ok"

    app = Application(features=[Feature(name="accounts", routers=[router])]).build(
        FastAPI()
    )
    with TestClient(app) as client:
        assert client.get("/me").status_code == 401
        assert (
            client.get("/me", headers={"Authorization": "Bearer example"}).status_code
            == 200
        )
    assert app.openapi()["paths"]["/me"]["get"]["security"] == [{"HTTPBearer": []}]
