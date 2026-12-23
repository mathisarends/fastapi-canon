from dataclasses import dataclass

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import HTTPConnection

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Gate,
    Inject,
    Router,
    WebSocket,
    WebSocketNamespace,
    authenticated,
    gate,
)
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.websockets.testing import CallFailed, WebSocketTestClient


class LoginRequired(Exception):
    pass


@dataclass(frozen=True)
class Identity:
    name: str


@dataclass(frozen=True)
class Room:
    name: str


@authenticated(error=Error(error=LoginRequired, status=401, code="login_required"))
async def signed_in(connection: HTTPConnection) -> Identity:
    raise LoginRequired()


@gate(requires=signed_in)
async def is_admin(identity: Inject[Identity]) -> bool:
    return identity.name == "admin"


@gate(requires=signed_in)
async def open_room(room: str, identity: Inject[Identity]) -> Room:
    return Room(f"{room} of {identity.name}")


@gate
async def unused() -> bool:
    return True


def _composition(*, socket_gate: Gate | tuple[Gate, ...] = ()) -> Composition:
    router = Router(requires=signed_in)

    @router.get("/me")
    async def me(identity: Inject[Identity]) -> str:
        return identity.name

    @router.get("/admin", requires=is_admin)
    async def admin() -> str:
        return "welcome"

    rooms = WebSocketNamespace("rooms")

    @rooms.method(requires=signed_in)
    async def whoami(identity: Inject[Identity]) -> str:
        return identity.name

    @rooms.method(requires=open_room)
    async def enter(room: str, opened: Inject[Room]) -> str:
        return opened.name

    @rooms.method(requires=is_admin)
    async def close() -> str:
        return "closed"

    socket = WebSocket("/ws", namespaces=[rooms], requires=socket_gate)
    feature = Feature(name="rooms", routers=[router], sockets=[socket])
    return Composition(features=[feature])


ADA = Identity("ada")


def test_a_replaced_identity_reaches_http_handlers_and_later_gates() -> None:
    app = _composition().override(signed_in.returning(ADA)).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/me").json() == "ada"
        assert client.get("/admin").json()["code"] == "forbidden"


def test_replacing_a_gate_keeps_the_gates_it_requires() -> None:
    composition = _composition().override(is_admin.returning(True))
    with TestClient(composition.build(FastAPI())) as client:
        assert client.get("/admin").json()["code"] == "login_required"

    signed = composition.override(signed_in.returning(ADA)).build(FastAPI())
    with TestClient(signed) as client:
        assert client.get("/admin").json() == "welcome"


def test_the_latest_result_of_a_gate_wins_and_the_original_stays_unchanged() -> None:
    original = _composition()
    app = original.override(
        signed_in.returning(ADA), signed_in.returning(Identity("admin"))
    ).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/admin").json() == "welcome"
    with TestClient(original.build(FastAPI())) as client:
        assert client.get("/me").status_code == 401


@pytest.mark.parametrize("socket_gate", [(), signed_in])
async def test_replaced_gates_apply_to_websocket_calls(
    socket_gate: Gate | tuple[Gate, ...],
) -> None:
    app = (
        _composition(socket_gate=socket_gate)
        .override(signed_in.returning(ADA), open_room.returning(Room("fake")))
        .build(FastAPI())
    )
    async with WebSocketTestClient(app, "/ws") as client:
        assert await client.request("rooms.whoami") == "ada"
        assert await client.request("rooms.enter", {"room": "kitchen"}) == "fake"
        with pytest.raises(CallFailed) as failure:
            await client.request("rooms.close")
    assert failure.value.code == "forbidden"


def test_a_gate_result_survives_feature_selection() -> None:
    composition = _composition().override(signed_in.returning(ADA))
    app = composition.for_test(features=["rooms"]).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/me").json() == "ada"


def test_a_result_must_match_the_gate() -> None:
    with pytest.raises(
        ConfigurationError, match=r"'signed_in' must return .* Identity"
    ):
        signed_in.returning(Room("kitchen"))
    with pytest.raises(ConfigurationError, match=r"'is_admin' must return .* bool"):
        is_admin.returning(ADA)


def test_an_override_of_an_unused_gate_is_rejected() -> None:
    composition = _composition().override(unused.returning(True))
    with pytest.raises(FeatureConfigurationError, match="'unused', which no operation"):
        composition.build(FastAPI())
