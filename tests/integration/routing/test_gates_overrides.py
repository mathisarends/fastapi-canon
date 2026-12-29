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
    authenticated,
    gate,
    public,
)
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.testing import WebSocketTestClient
from fastapi_canon.websockets.testing import CallFailed


class LoginRequired(Exception):
    pass


@dataclass(frozen=True)
class Identity:
    name: str


@dataclass(frozen=True)
class Room:
    name: str


@authenticated(denied=Error(error=LoginRequired, status=401, code="login_required"))
async def signed_in(connection: HTTPConnection) -> Identity:
    raise LoginRequired


@gate(requires=signed_in)
async def is_admin(identity: Inject[Identity]) -> bool:
    return identity.name == "admin"


@gate(requires=signed_in)
async def open_room(room: str, identity: Inject[Identity]) -> Room:
    return Room(f"{room} of {identity.name}")


@gate()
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

    rooms = Router(
        namespace="rooms", websocket=WebSocket("/ws", requires=socket_gate or public)
    )

    @rooms.ws.method(requires=signed_in)
    async def whoami(identity: Inject[Identity]) -> str:
        return identity.name

    @rooms.ws.method(requires=open_room)
    async def enter(room: str, opened: Inject[Room]) -> str:
        return opened.name

    @rooms.ws.method(requires=is_admin)
    async def close() -> str:
        return "closed"

    feature = Feature(name="rooms", routers=[router, rooms])
    return Composition(features=[feature])


def _with_health(composition: Composition) -> Composition:
    router = Router(requires=public)

    @router.get("/health")
    async def health() -> str:
        return "ok"

    return Composition(
        features=[*composition.features, Feature(name="health", routers=[router])]
    )


ADA = Identity("ada")


def test_a_replaced_identity_reaches_http_handlers_and_later_gates() -> None:
    app = _composition().override(signed_in.returning(ADA)).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/me").json() == "ada"
        assert client.get("/admin").json()["code"] == "forbidden"


def test_replacing_a_gate_keeps_the_gates_it_requires() -> None:
    allowed = is_admin.returning(True)  # noqa: FBT003 -- the gate returns a boolean
    composition = _composition().override(allowed)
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


@pytest.mark.parametrize("override_first", [True, False])
def test_a_selection_without_the_gate_still_builds(override_first: bool) -> None:
    composition = _with_health(_composition())
    result = signed_in.returning(ADA)
    if override_first:
        selected = composition.override(result).for_test(features=["health"])
    else:
        selected = composition.for_test(features=["health"]).override(result)
    with TestClient(selected.build(FastAPI())) as client:
        assert client.get("/health").json() == "ok"


def test_a_selection_still_rejects_an_unused_gate() -> None:
    selected = _with_health(_composition()).for_test(features=["health"])
    replacement = unused.returning(True)  # noqa: FBT003 -- the gate returns a boolean
    with pytest.raises(FeatureConfigurationError, match="'unused', which no operation"):
        selected.override(replacement).build(FastAPI())


async def test_a_gate_of_the_root_router_can_be_replaced_without_an_app() -> None:
    composition = Composition(router_factory=lambda: Router(requires=signed_in))
    async with composition.override(signed_in.returning(ADA)).container() as container:
        assert container.registry is not None


def test_a_result_must_match_the_gate() -> None:
    with pytest.raises(
        ConfigurationError, match=r"'signed_in' must return .* Identity"
    ):
        signed_in.returning(Room("kitchen"))
    with pytest.raises(ConfigurationError, match=r"'is_admin' must return .* bool"):
        is_admin.returning(ADA)


def test_an_override_of_an_unused_gate_is_rejected() -> None:
    replacement = unused.returning(True)  # noqa: FBT003 -- the gate returns a boolean
    composition = _composition().override(replacement)
    with pytest.raises(FeatureConfigurationError) as failure:
        composition.build(FastAPI())
    assert "'unused', which no operation requires" in str(failure.value)
    assert "Hint: Override a gate that a router" in str(failure.value)


def test_a_gate_without_a_result_is_not_an_override() -> None:
    with pytest.raises(
        FeatureConfigurationError, match=r"signed_in\.returning\(value\)"
    ):
        _composition().override(signed_in)  # type: ignore[arg-type]  # Invalid argument under test.


def test_a_gate_result_is_not_a_provider() -> None:
    feature = Feature(
        name="rooms",
        providers=[signed_in.returning(ADA)],  # type: ignore[list-item]  # Invalid argument under test.
    )
    with pytest.raises(FeatureConfigurationError, match=r"composition\.override"):
        Composition(features=[feature]).build(FastAPI())
