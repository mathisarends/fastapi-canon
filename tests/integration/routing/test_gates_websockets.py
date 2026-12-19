from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

import pytest
from dishka import Provider, Scope, provide
from fastapi import FastAPI, Path
from fastapi.testclient import TestClient
from starlette.requests import HTTPConnection
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from fastapi_canon import (
    APIRouter,
    Composition,
    Error,
    Feature,
    Inject,
    authenticated,
    export_contracts,
    gate,
)
from fastapi_canon.integrations.websockets import (
    ProtocolDefinitionError,
    RpcSocket,
    WebSocketChannel,
)


class LoginRequired(Exception):
    pass


class ProjectMissing(Exception):
    pass


@dataclass(frozen=True)
class Account:
    name: str


@authenticated(error=Error(LoginRequired, status=401, code="login_required"))
async def signed_in(connection: HTTPConnection) -> Account:
    name = connection.cookies.get("access")
    if not name:
        raise LoginRequired
    return Account(name)


missing = Error(ProjectMissing, status=404, code="project_missing")


@gate(requires=signed_in, raises=[missing])
async def visible(project_id: int) -> bool:
    if project_id == 0:
        raise ProjectMissing
    return project_id == 7


@gate(requires=visible)
def owner(user: Inject[Account]) -> bool:
    return user.name == "alice"


@pytest.mark.parametrize(
    ("kind", "section"),
    [
        ("socket", "x-rpckit-sockets"),
        ("stream", "x-rpckit-binary-streams"),
        ("channel", "servers"),
    ],
)
def test_router_and_endpoint_gates_run_before_accept(kind: str, section: str) -> None:
    child = APIRouter(prefix="/projects/{project_id}")
    path = "/live"
    if kind == "socket":

        @child.socket(path, requires=owner)
        async def live(socket: Inject[RpcSocket], user: Inject[Account]) -> None:
            await socket.send(user.name)

    elif kind == "stream":

        @child.stream(path, requires=owner)
        async def frames(user: Inject[Account]) -> AsyncIterator[bytes]:
            yield user.name.encode()

    else:
        channel = WebSocketChannel()

        @channel.method()
        async def name(user: Inject[Account]) -> str:
            return user.name

        child.include_channel(channel, path=path, requires=owner)

    parent = APIRouter(requires=signed_in, include=[child])
    app = _app(parent)
    with TestClient(app) as client:
        for project, name_cookie, status in (
            (7, "", 401),
            (7, "bob", 403),
            (0, "alice", 404),
        ):
            with (
                pytest.raises(WebSocketDenialResponse) as denied,
                client.websocket_connect(
                    f"/projects/{project}/live",
                    headers={"cookie": f"access={name_cookie}"},
                ),
            ):
                pytest.fail("The handshake was accepted")
            assert denied.value.status_code == status

        with client.websocket_connect(
            "/projects/7/live", headers={"cookie": "access=alice"}
        ) as socket:
            if kind == "socket":
                name_received = socket.receive_text()
            elif kind == "stream":
                name_received = socket.receive_bytes().decode()
            else:
                socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "name"})
                name_received = socket.receive_json()["result"]
            assert name_received == "alice"
    document = export_contracts(app, kinds=["openrpc"]).documents["openrpc"]
    errors = document[section][0]["x-canon-handshake-errors"]
    assert [(item["status"], item["code"]) for item in errors] == [
        (401, "login_required"),
        (403, "forbidden"),
        (404, "project_missing"),
    ]


def test_mixed_router_shares_identity_and_releases_gate_resources_before_serving() -> (
    None
):
    lifecycle: list[str] = []

    class Access(Provider):
        @provide(scope=Scope.REQUEST)
        async def access(self) -> AsyncIterator[int]:
            lifecycle.append("enter")
            try:
                yield 7
            finally:
                lifecycle.append("exit")

    @gate(requires=signed_in)
    def member(project_id: int, allowed: Inject[int]) -> bool:
        return project_id == allowed

    router = APIRouter(prefix="/projects", requires=signed_in)

    @router.get("/{project_id}", requires=member)
    async def read(user: Inject[Account]) -> str:
        return user.name

    @router.socket("/{project_id}/live", requires=member)
    async def live(socket: Inject[RpcSocket], user: Inject[Account]) -> None:
        lifecycle.append("serving")
        await socket.send(user.name)

    app = Composition(
        features=[Feature(name="projects", routers=[router], providers=[Access])]
    ).build(FastAPI())
    with TestClient(app) as client:
        client.cookies.set("access", "alice")
        assert client.get("/projects/7").json() == "alice"
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect("/projects/8/live"),
        ):
            pytest.fail("The handshake was accepted")
        assert denied.value.status_code == 403
        with client.websocket_connect("/projects/7/live") as socket:
            assert socket.receive_text() == "alice"
    assert lifecycle == ["enter", "exit", "enter", "exit", "enter", "exit", "serving"]


def test_rpc_gates_check_each_call_and_open_before_acknowledgement() -> None:
    invoked: list[int] = []
    router = APIRouter(requires=signed_in)
    channel = WebSocketChannel(namespace="projects")

    @channel.method(requires=owner)
    async def read(project_id: int, user: Inject[Account]) -> str:
        invoked.append(project_id)
        return user.name

    @channel.stream(requires=owner)
    async def events(project_id: int) -> AsyncIterator[int]:
        invoked.append(project_id)
        yield project_id

    router.include_channel(channel, path="/rpc", strict_errors=True)
    app = _app(router)
    with TestClient(app) as client:
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect("/rpc"),
        ):
            pytest.fail("The handshake was accepted")
        assert denied.value.status_code == 401
        with client.websocket_connect(
            "/rpc", headers={"cookie": "access=alice"}
        ) as socket:
            for index, (method, project_id, code) in enumerate(
                (
                    ("read", 8, "forbidden"),
                    ("read", 0, "project_missing"),
                    ("events.open", 8, "forbidden"),
                    ("events.open", 0, "project_missing"),
                    ("read", 7, None),
                    ("events.open", 7, None),
                )
            ):
                socket.send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": index,
                        "method": f"projects.{method}",
                        "params": {"project_id": project_id},
                    }
                )
                reply = socket.receive_json()
                assert reply["id"] == index
                if code is not None:
                    assert reply["error"]["data"]["problem"]["code"] == code
                elif method == "read":
                    assert reply["result"] == "alice"
                else:
                    stream_id = reply["result"]["streamId"]
                    assert socket.receive_json()["params"] == {
                        "streamId": stream_id,
                        "payload": 7,
                    }
    assert invoked == [7, 7]
    document = export_contracts(app, kinds=["openrpc"]).documents["openrpc"]
    for operation in (document["methods"][0], document["x-rpc-streams"][0]):
        assert {item["x-rpckit-code"] for item in operation["errors"]} == {
            "login_required",
            "forbidden",
            "project_missing",
        }


def test_rpc_gate_uses_validated_path_and_rejects_spoofed_parameters() -> None:
    router = APIRouter(requires=signed_in)
    channel = WebSocketChannel()

    @channel.method(requires=owner)
    async def view(project_id: Annotated[int, Path()]) -> int:
        return project_id

    router.include_channel(channel, path="/projects/{project_id}")
    with (
        TestClient(_app(router)) as client,
        client.websocket_connect(
            "/projects/8", headers={"cookie": "access=alice"}
        ) as socket,
    ):
        request = {"jsonrpc": "2.0", "id": 1, "method": "view"}
        socket.send_json({**request, "params": {"project_id": 7}})
        assert socket.receive_json()["error"]["code"] == -32602
        socket.send_json(request)
        assert socket.receive_json()["error"]["data"]["problem"]["code"] == "forbidden"


def test_rpc_preflight_sees_injections_used_only_for_stream_admission() -> None:
    channel = WebSocketChannel()

    @gate
    def needs_service(service: Inject[Account]) -> bool:
        return service.name == "alice"

    @channel.stream(requires=needs_service)
    async def changes(project_id: int) -> AsyncIterator[int]:
        yield project_id

    router = APIRouter()
    router.include_channel(channel, path="/rpc")
    composition = Composition(features=[Feature(name="projects", routers=[router])])
    [issue] = composition.check(FastAPI()).issues
    assert issue.code == "canon.providers.E002"
    assert "Account" in issue.message


async def test_standalone_rpc_rejection_uses_the_declared_error() -> None:
    channel = WebSocketChannel()

    @channel.method(requires=owner)
    async def read(project_id: int) -> int:
        return project_id

    server = channel.create_server(context=Account("alice"))
    result = await server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "read",
            "params": {"project_id": 0},
        }
    )
    assert result is not None
    assert result.model_dump()["error"]["data"]["problem"]["code"] == "project_missing"


def test_missing_rpc_gate_argument_is_a_configuration_error() -> None:
    channel = WebSocketChannel()

    @channel.method(requires=owner)
    async def view(other_id: int) -> int:
        return other_id

    with pytest.raises(ProtocolDefinitionError, match="project_id"):
        channel.freeze()


def test_socket_raises_maps_failure_after_accept_to_close() -> None:
    router = APIRouter()

    @router.socket("/live", raises=[missing])
    async def live(socket: Inject[RpcSocket]) -> None:
        await socket.send("open")
        raise ProjectMissing

    with (
        TestClient(_app(router)) as client,
        client.websocket_connect("/live") as socket,
    ):
        assert socket.receive_text() == "open"
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_text()
        assert closed.value.code == 1008


@pytest.mark.parametrize("at_handshake", [True, False])
def test_rpc_service_and_stream_reuse_one_authenticated_account(
    at_handshake: bool,
) -> None:
    logins: list[Account] = []

    @dataclass(frozen=True, slots=True)
    class Service:
        actor: Account

    class Accounts:
        def lookup(self, name: str) -> Account:
            account = Account(name)
            logins.append(account)
            return account

    services = Provider(scope=Scope.REQUEST)
    services.provide(Service)
    services.provide(Accounts)

    @authenticated(error=Error(LoginRequired, status=401, code="login_required"))
    async def login(connection: HTTPConnection, accounts: Inject[Accounts]) -> Account:
        name = connection.cookies.get("access")
        if not name:
            raise LoginRequired
        return accounts.lookup(name)

    @gate(requires=login)
    def allowed(user: Inject[Account]) -> bool:
        return user is logins[-1]

    channel = WebSocketChannel()

    @channel.method(requires=allowed)
    async def me(user: Inject[Account], service: Inject[Service]) -> str:
        assert service.actor is user is logins[-1]
        return user.name

    @channel.stream(requires=allowed)
    async def events(
        user: Inject[Account], service: Inject[Service]
    ) -> AsyncIterator[str]:
        assert service.actor is user is logins[-1]
        yield user.name

    router = APIRouter(requires=login if at_handshake else ())
    router.include_channel(channel, path="/rpc")
    app = Composition(
        features=[Feature(name="test", routers=[router], providers=[services])]
    ).build(FastAPI())
    with TestClient(app) as client:
        with client.websocket_connect(
            "/rpc", headers={"cookie": "access=alice"}
        ) as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "me"})
            assert socket.receive_json()["result"] == "alice"
            socket.send_json({"jsonrpc": "2.0", "id": 2, "method": "events.open"})
            assert "streamId" in socket.receive_json()["result"]
            assert socket.receive_json()["params"]["payload"] == "alice"
        assert len(logins) == 1


def test_public_socket_denies_unauthenticated_rpc_calls_before_dispatch() -> None:
    channel = WebSocketChannel()

    @channel.method(requires=signed_in)
    async def me(user: Inject[Account]) -> str:
        return user.name

    router = APIRouter()
    router.include_channel(channel, path="/rpc")
    with TestClient(_app(router)) as client, client.websocket_connect("/rpc") as socket:
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "me"})
        assert (
            socket.receive_json()["error"]["data"]["problem"]["code"]
            == "login_required"
        )


def _app(router: APIRouter) -> FastAPI:
    return Composition(features=[Feature(name="projects", routers=[router])]).build(
        FastAPI()
    )
