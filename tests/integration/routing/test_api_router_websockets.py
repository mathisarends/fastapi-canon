from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated

import pytest
from fastapi import APIRouter as FastAPIRouter
from fastapi import Depends, FastAPI, Header
from fastapi import WebSocket as FastAPIWebSocket
from fastapi.testclient import TestClient
from starlette.requests import HTTPConnection
from starlette.routing import WebSocketRoute
from starlette.testclient import WebSocketDenialResponse, WebSocketTestSession

from fastapi_canon import APIRouter, Composition, Error, Feature, Inject, authenticated
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.websockets import (
    Middleware,
    ProtocolDefinitionError,
    RpcConnectionScope,
    RpcErrorBinding,
    RpcRejection,
    Socket,
    WebSocket,
)


@dataclass(frozen=True)
class User:
    name: str


class Unauthorized(Exception):
    pass


class Unknown(Exception):
    pass


UNAUTHORIZED = RpcErrorBinding(Unauthorized, rejection=RpcRejection.UNAUTHORIZED)
UNKNOWN = RpcErrorBinding(Unknown, rejection=RpcRejection.NOT_FOUND)


async def authenticate(
    token: Annotated[str | None, Header(alias="X-User")] = None,
) -> User:
    if token is None:
        raise Unauthorized("Sign in")
    if token == "unknown":
        raise Unknown("Unknown user")
    return User(token)


@dataclass
class Recorder(Middleware):
    label: str
    events: list[str]

    @asynccontextmanager
    async def connection(self, scope: RpcConnectionScope) -> AsyncGenerator[None]:
        self.events.append(f"{self.label}:open")
        try:
            yield
        finally:
            self.events.append(f"{self.label}:close")


@authenticated(error=Error(error=Unauthorized, status=401, code="sign_in_required"))
async def signed_in(connection: HTTPConnection) -> User:
    return await authenticate(connection.headers.get("X-User"))


@pytest.mark.parametrize("kind", ["channel", "socket", "stream"])
def test_context_admits_each_connection_before_accepting_it(kind: str) -> None:
    events: list[str] = []
    router = APIRouter(prefix="/me", namespace="me")
    endpoint = {
        "context": authenticate,
        "middleware": [Recorder("first", events), Recorder("second", events)],
        "rejects": [UNAUTHORIZED],
    }
    if kind == "channel":
        session = WebSocket("/session", default_namespace="me", **endpoint)

        @session.method()
        async def name(user: Inject[User]) -> str:
            return user.name

        router.include_websocket(session)

    elif kind == "socket":

        @router.socket("/session", **endpoint)
        async def echo(socket: Inject[Socket], user: Inject[User]) -> None:
            await socket.send(user.name)

    else:

        @router.stream("/session", **endpoint)
        async def frames(user: Inject[User]) -> AsyncIterator[bytes]:
            yield user.name.encode()

    app = Composition(features=[Feature(name="me", routers=[router])]).build(FastAPI())

    with TestClient(app) as client:
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect("/me/session"),
        ):
            pass
        assert denied.value.status_code == 401
        assert events == [
            "first:open",
            "second:open",
            "second:close",
            "first:close",
        ]
        with (
            client.websocket_connect("/me/session", headers={"X-User": "ada"}) as ada,
            client.websocket_connect("/me/session", headers={"X-User": "bob"}) as bob,
        ):
            assert [_receive(kind, ada), _receive(kind, bob)] == ["ada", "bob"]


def test_one_error_declaration_answers_http_and_rejects_the_handshake() -> None:
    sign_in_required = Error(
        error=Unauthorized,
        status=401,
        code="sign_in_required",
        title="Sign in first",
    )
    router = APIRouter(
        prefix="/me",
        raises=[sign_in_required],
    )

    @router.get("/name", dependencies=[Depends(authenticate)])
    async def name() -> str:
        return "ada"

    @router.stream("/session", context=authenticate)
    async def frames(user: Inject[User]) -> AsyncIterator[bytes]:
        yield user.name.encode()

    app = Composition(features=[Feature(name="me", routers=[router])]).build(FastAPI())

    with TestClient(app) as client:
        problem = client.get("/me/name")
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect("/me/session"),
        ):
            pass

    assert (problem.status_code, problem.json()["code"]) == (401, "sign_in_required")
    assert (denied.value.status_code, denied.value.text) == (401, "Sign in first")


def test_error_status_without_a_rejection_is_refused_at_declaration() -> None:
    conflict = Error(error=Unknown, status=409, code="user_conflict")

    with pytest.raises(ProtocolDefinitionError, match="status 409"):
        APIRouter(raises=[conflict]).stream("/session")(_frames)


async def _frames() -> AsyncIterator[bytes]:
    yield b""


@pytest.mark.parametrize("native_wrapper", [False, True])
def test_mount_context_is_preserved_through_router_inclusion(
    native_wrapper: bool,
) -> None:
    parent = APIRouter()
    child = APIRouter(prefix="/users")

    @child.stream(
        "/me",
        context=authenticate,
        middleware=[Middleware()],
        rejects=[UNAUTHORIZED, UNKNOWN],
    )
    async def me(user: Inject[User]) -> AsyncIterator[bytes]:
        yield user.name.encode()

    if native_wrapper:
        wrapper = FastAPIRouter()
        wrapper.include_router(child)
        parent.include_router(wrapper)
    else:
        parent.include_router(child)
    app = Composition(features=[Feature(name="users", routers=[parent])]).build(
        FastAPI()
    )

    with TestClient(app) as client:
        for headers, status in (({}, 401), ({"X-User": "unknown"}, 404)):
            with (
                pytest.raises(WebSocketDenialResponse) as denied,
                client.websocket_connect("/users/me", headers=headers),
            ):
                pass
            assert denied.value.status_code == status


async def anonymous(user: Inject[Socket]) -> None:
    await user.close()


async def native(websocket: FastAPIWebSocket) -> None:
    await websocket.close()


def test_gate_rejects_an_included_native_websocket() -> None:
    parent = APIRouter(requires=signed_in)
    included = FastAPIRouter()
    included.add_api_websocket_route("/native", native)
    with pytest.raises(ConfigurationError, match="cannot inherit Canon gates"):
        parent.include_router(included)
    assert parent.routes == []


def test_protected_routers_reject_their_own_native_websockets() -> None:
    router = APIRouter(requires=signed_in)

    with pytest.raises(ConfigurationError, match="cannot inherit Canon gates"):
        router.websocket("/native")(native)


def test_protected_routers_reject_starlette_websocket_registration() -> None:
    router = APIRouter(requires=signed_in)

    with pytest.raises(ConfigurationError, match="cannot inherit Canon gates"):
        router.add_websocket_route("/native", native)
    assert router.routes == []


def test_unprotected_constructor_routes_cannot_be_installed() -> None:
    router = APIRouter(
        requires=signed_in,
        routes=[WebSocketRoute("/native", native)],
    )
    app = FastAPI()
    routes = tuple(app.routes)
    with pytest.raises(ConfigurationError, match="cannot inherit Canon gates"):
        Composition(features=[Feature(name="users", routers=[router])]).build(app)
    assert tuple(app.routes) == routes


def test_late_native_child_routes_cannot_bypass_gates() -> None:
    parent = APIRouter(requires=signed_in)
    parent.socket("/protected")(anonymous)
    child = FastAPIRouter()
    parent.include_router(child)
    app = Composition(features=[Feature(name="users", routers=[parent])]).build(
        FastAPI()
    )
    calls: list[str] = []

    async def late(websocket: FastAPIWebSocket) -> None:
        calls.append("unauthenticated")
        await websocket.accept()
        await websocket.close()

    with TestClient(app) as client:
        with client.websocket_connect("/protected", headers={"X-User": "ada"}):
            pass
        child.add_api_websocket_route("/late", late)
        with (
            pytest.raises(ConfigurationError, match="cannot inherit Canon gates"),
            client.websocket_connect("/late"),
        ):
            pass
    assert calls == []


def test_check_leaves_feature_router_reusable_without_gates() -> None:
    child = APIRouter()
    feature = Feature(name="chat", routers=[child])
    protected = Composition(
        features=[feature],
        router_factory=lambda: APIRouter(requires=signed_in),
    )
    assert not protected.check(FastAPI()).has_errors

    child.websocket("/chat")(native)
    assert not Composition(features=[feature]).check(FastAPI()).has_errors
    assert protected.check(FastAPI()).has_errors


def test_late_nested_channel_still_requires_parent_authentication() -> None:
    grandchild = APIRouter()
    parent = APIRouter(requires=signed_in, include=[APIRouter(include=[grandchild])])
    grandchild.socket("/anonymous")(anonymous)
    app = Composition(features=[Feature(name="chat", routers=[parent])]).build(
        FastAPI()
    )
    with TestClient(app) as client:
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect("/anonymous"),
        ):
            pass
        assert denied.value.status_code == 401


def _receive(kind: str, socket: WebSocketTestSession) -> str:
    if kind == "channel":
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "me.name"})
        return str(socket.receive_json()["result"])
    if kind == "socket":
        return str(socket.receive_text())
    return bytes(socket.receive_bytes()).decode()
