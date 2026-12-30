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
    Application,
    Error,
    Feature,
    Inject,
    Router,
    WebSocket,
    authenticated,
    export_contracts,
    gate,
)
from fastapi_canon.websockets import Connection, Socket
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from tests.fixtures.websocket_calls import server_for


class LoginRequired(Exception):
    pass


class ProjectMissing(Exception):
    pass


@dataclass(frozen=True)
class Account:
    name: str


@authenticated(denied=Error(error=LoginRequired, status=401, code="login_required"))
async def signed_in(connection: HTTPConnection) -> Account:
    name = connection.cookies.get("access")
    if not name:
        raise LoginRequired
    return Account(name)


missing = Error(error=ProjectMissing, status=404, code="project_missing")


@gate(requires=signed_in, raises=[missing])
async def visible(project_id: int) -> bool:
    if project_id == 0:
        raise ProjectMissing
    return project_id == 7


@gate(requires=visible)
def owner(user: Inject[Account]) -> bool:
    return user.name == "alice"


class LoginUnavailable(Exception):
    pass


login_unavailable = Error(error=LoginUnavailable, status=503, code="login_unavailable")


@authenticated(
    denied=Error(error=LoginRequired, status=401, code="login_required"),
    raises=[login_unavailable],
)
async def configured(connection: HTTPConnection) -> Account:
    if "outage" in connection.query_params:
        raise LoginUnavailable
    return Account("alice")


def test_authentication_declares_its_further_failures_on_every_transport() -> None:
    public = Router(websocket=WebSocket("/calls"))

    @public.ws.method(requires=configured)
    async def me(user: Inject[Account]) -> str:
        return user.name

    private = Router(requires=configured)

    @private.get("/me")
    async def read(user: Inject[Account]) -> str:
        return user.name

    @private.socket("/live")
    async def live(socket: Inject[Socket]) -> None:
        await socket.send("ready")

    app = Application(
        features=[Feature(name="accounts", routers=[public, private])]
    ).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/me?outage=1").json()["code"] == "login_unavailable"
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect("/live?outage=1"),
        ):
            pytest.fail("The handshake was accepted")
        assert denied.value.status_code == 503
        with client.websocket_connect("/calls?outage=1") as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "me"})
            problem = socket.receive_json()["error"]["data"]["problem"]
            assert problem["code"] == "login_unavailable"
    assert {"401", "503"} <= set(app.openapi()["paths"]["/me"]["get"]["responses"])
    document = export_contracts(app, kinds=["openrpc"]).documents["openrpc"]
    assert [item["x-canon-code"] for item in document["methods"][0]["errors"]] == [
        "login_required",
        "login_unavailable",
    ]
    assert [
        item["code"]
        for item in document["x-canon-sockets"][0]["x-canon-handshake-errors"]
    ] == ["login_required", "login_unavailable"]


@pytest.mark.parametrize(
    ("kind", "section"),
    [
        ("socket", "x-canon-sockets"),
        ("stream", "x-canon-binary-streams"),
        ("channel", "servers"),
    ],
)
def test_router_and_endpoint_gates_run_before_accept(kind: str, section: str) -> None:
    path = "/live"
    child = Router(
        prefix="/projects/{project_id}",
        websocket=WebSocket(path, requires=owner) if kind == "channel" else None,
    )
    if kind == "socket":

        @child.socket(path, requires=owner)
        async def live(socket: Inject[Socket], user: Inject[Account]) -> None:
            await socket.send(user.name)

    elif kind == "stream":

        @child.stream(path, requires=owner)
        async def frames(user: Inject[Account]) -> AsyncIterator[bytes]:
            yield user.name.encode()

    else:

        @child.ws.method()
        async def name(user: Inject[Account]) -> str:
            return user.name

    parent = Router(requires=signed_in, include=[child])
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

    router = Router(prefix="/projects", requires=signed_in)

    @router.get("/{project_id}", requires=member)
    async def read(user: Inject[Account]) -> str:
        return user.name

    @router.socket("/{project_id}/live", requires=member)
    async def live(socket: Inject[Socket], user: Inject[Account]) -> None:
        lifecycle.append("serving")
        await socket.send(user.name)

    app = Application(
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


def test_call_gates_check_each_call_and_open_before_acknowledgement() -> None:
    invoked: list[int] = []
    router = Router(
        namespace="projects", requires=signed_in, websocket=WebSocket("/ws")
    )

    @router.ws.method(requires=owner)
    async def read(project_id: int, user: Inject[Account]) -> str:
        invoked.append(project_id)
        return user.name

    @router.ws.stream(requires=owner)
    async def events(project_id: int) -> AsyncIterator[int]:
        invoked.append(project_id)
        yield project_id

    app = _app(router)
    with TestClient(app) as client:
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect("/ws"),
        ):
            pytest.fail("The handshake was accepted")
        assert denied.value.status_code == 401
        with client.websocket_connect(
            "/ws", headers={"cookie": "access=alice"}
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
    for operation in (document["methods"][0], document["x-canon-streams"][0]):
        assert {item["x-canon-code"] for item in operation["errors"]} == {
            "login_required",
            "forbidden",
            "project_missing",
        }


def test_websocket_gate_uses_validated_path_and_rejects_spoofed_parameters() -> None:
    router = Router(requires=signed_in, websocket=WebSocket("/projects/{project_id}"))

    @router.ws.method(requires=owner)
    async def view(project_id: Annotated[int, Path()]) -> int:
        return project_id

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


def test_websocket_preflight_sees_injections_used_only_for_stream_admission() -> None:
    router = Router(websocket=WebSocket("/ws"))

    @gate()
    def needs_service(service: Inject[Account]) -> bool:
        return service.name == "alice"

    @router.ws.stream(requires=needs_service)
    async def changes(project_id: int) -> AsyncIterator[int]:
        yield project_id

    composition = Application(features=[Feature(name="projects", routers=[router])])
    [issue] = composition.check(FastAPI()).issues
    assert issue.code == "canon.providers.E002"
    assert "Account" in issue.message


async def test_standalone_websocket_rejection_uses_the_declared_error() -> None:
    channel = Router()

    @channel.ws.method(requires=owner)
    async def read(project_id: int) -> int:
        return project_id

    server = server_for(channel, Account("alice"))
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


def test_conflicting_websocket_gate_argument_is_a_configuration_error() -> None:
    router = Router(websocket=WebSocket("/ws"))

    @router.ws.method(requires=owner)
    async def view(project_id: str) -> str:
        return project_id

    with pytest.raises(ProtocolDefinitionError, match="project_id"):
        Feature(name="projects", routers=[router])
    assert router.routes == []


def test_socket_raises_maps_failure_after_accept_to_close() -> None:
    router = Router()

    @router.socket("/live", raises=[missing])
    async def live(socket: Inject[Socket]) -> None:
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
def test_websocket_service_and_stream_reuse_one_authenticated_account(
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

    @authenticated(denied=Error(error=LoginRequired, status=401, code="login_required"))
    async def login(connection: HTTPConnection, accounts: Inject[Accounts]) -> Account:
        name = connection.cookies.get("access")
        if not name:
            raise LoginRequired
        return accounts.lookup(name)

    @gate(requires=login)
    def allowed(user: Inject[Account]) -> bool:
        return user is logins[-1]

    router = Router(requires=login if at_handshake else (), websocket=WebSocket("/ws"))

    @router.ws.method(requires=allowed)
    async def me(user: Inject[Account], service: Inject[Service]) -> str:
        assert service.actor is user is logins[-1]
        return user.name

    @router.ws.stream(requires=allowed)
    async def events(
        user: Inject[Account], service: Inject[Service]
    ) -> AsyncIterator[str]:
        assert service.actor is user is logins[-1]
        yield user.name

    app = Application(
        features=[Feature(name="test", routers=[router], providers=[services])]
    ).build(FastAPI())
    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws", headers={"cookie": "access=alice"}
        ) as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "me"})
            assert socket.receive_json()["result"] == "alice"
            socket.send_json({"jsonrpc": "2.0", "id": 2, "method": "events.open"})
            assert "streamId" in socket.receive_json()["result"]
            assert socket.receive_json()["params"]["payload"] == "alice"
        assert len(logins) == 1


def test_public_socket_denies_unauthenticated_websocket_calls_before_dispatch() -> None:
    router = Router(websocket=WebSocket("/ws"))

    @router.ws.method(requires=signed_in)
    async def me(user: Inject[Account]) -> str:
        return user.name

    with TestClient(_app(router)) as client, client.websocket_connect("/ws") as socket:
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "me"})
        assert (
            socket.receive_json()["error"]["data"]["problem"]["code"]
            == "login_required"
        )


@pytest.mark.parametrize(
    "first,second", [(4102444800, 4070908800), (4070908800, 4102444800)]
)
def test_lazy_websocket_login_keeps_the_earliest_connection_deadline(
    first: int, second: int
) -> None:
    error = Error(error=LoginRequired, status=401, code="login_required")

    @authenticated(denied=error, expires_at=lambda account: first)
    async def login() -> Account:
        return Account("ada")

    @authenticated(denied=error, expires_at=lambda token: second)
    def authorize_device() -> str:
        return "device"

    router = Router(websocket=WebSocket("/ws"))

    @router.ws.method(requires=login)
    async def deadline(connection: Inject[Connection]) -> float | None:
        return connection.expires_at

    @router.ws.stream(requires=authorize_device)
    async def events(connection: Inject[Connection]) -> AsyncIterator[float]:
        assert connection.expires_at is not None
        yield connection.expires_at

    with TestClient(_app(router)) as client, client.websocket_connect("/ws") as socket:
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "deadline"})
        assert socket.receive_json()["result"] == first
        socket.send_json({"jsonrpc": "2.0", "id": 2, "method": "events.open"})
        assert "streamId" in socket.receive_json()["result"]
        assert socket.receive_json()["params"]["payload"] == min(first, second)


def test_expired_login_is_denied_before_accept_without_changing_http() -> None:
    @authenticated(
        denied=Error(error=LoginRequired, status=401, code="login_required"),
        expires_at=lambda account: 1.0,
    )
    def login() -> Account:
        return Account("ada")

    router = Router(requires=login)

    @router.get("/me")
    async def me(account: Inject[Account]) -> str:
        return account.name

    @router.socket("/live")
    async def live(socket: Inject[Socket]) -> None:
        pytest.fail("Expired credentials reached the handler")

    with TestClient(_app(router)) as client:
        assert client.get("/me").json() == "ada"
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect("/live"),
        ):
            pass
        assert denied.value.status_code == 401


def _app(router: Router) -> FastAPI:
    return Application(features=[Feature(name="projects", routers=[router])]).build(
        FastAPI()
    )


def test_gate_contributes_to_method_and_stream_without_forwarding_to_handler() -> None:
    router = Router(websocket=WebSocket("/ws"))

    @router.ws.method(requires=owner)
    async def view(user: Inject[Account]) -> str:
        return user.name

    @router.ws.stream(requires=owner)
    async def events() -> AsyncIterator[int]:
        yield 1

    app = _app(router)
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws", headers={"cookie": "access=alice"}) as socket,
    ):
        for method in ("view", "events.open"):
            request = {"jsonrpc": "2.0", "id": 1, "method": method}
            socket.send_json(request)
            assert socket.receive_json()["error"]["code"] == -32602
            socket.send_json({**request, "params": {"project_id": 8}})
            assert (
                socket.receive_json()["error"]["data"]["problem"]["code"] == "forbidden"
            )
            socket.send_json({**request, "params": {"project_id": 7}})
            result = socket.receive_json()["result"]
            if method == "view":
                assert result == "alice"
            else:
                assert result["streamId"]
                assert socket.receive_json()["params"]["payload"] == 1
    document = export_contracts(app, kinds=["openrpc"]).documents["openrpc"]
    (argument,) = document["methods"][0]["params"]
    assert argument["name"] == "project_id"
    assert argument["required"] is True
    assert argument["schema"]["type"] == "integer"


def test_gate_only_path_is_not_a_message_argument() -> None:
    router = Router(websocket=WebSocket("/projects/{project_id}"))

    @router.ws.method(requires=owner)
    async def view() -> int:
        return 1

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


def test_gate_and_handler_cannot_shadow_the_connection_path() -> None:
    router = Router(websocket=WebSocket("/projects/{project_id}"))

    @router.ws.method(requires=owner)
    async def view(project_id: int) -> int:
        return project_id

    with pytest.raises(ProtocolDefinitionError, match="project_id"):
        Feature(name="projects", routers=[router])


@pytest.mark.parametrize("parent", [True, False])
def test_gate_reads_connection_path_from_outer_router(parent: bool) -> None:
    router = Router(websocket=WebSocket("/ws"))

    @router.ws.method(requires=owner)
    async def view() -> int:
        return 1

    @router.ws.stream(requires=owner)
    async def events() -> AsyncIterator[int]:
        yield 1

    prefix = "/projects/{project_id}"
    root = Router(prefix=prefix, include=[router]) if parent else router
    feature = Feature(name="projects", routers=[root])
    app = Application(features=[feature], prefix="" if parent else prefix).build(
        FastAPI()
    )
    with TestClient(app, headers={"cookie": "access=alice"}) as client:
        with client.websocket_connect("/projects/7/ws") as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "view"})
            assert socket.receive_json()["result"] == 1
            socket.send_json({"jsonrpc": "2.0", "id": 2, "method": "events.open"})
            assert "streamId" in socket.receive_json()["result"]
        with client.websocket_connect("/projects/8/ws") as socket:
            request = {"jsonrpc": "2.0", "id": 1, "method": "view"}
            socket.send_json({**request, "params": {"project_id": 7}})
            assert socket.receive_json()["error"]["code"] == -32602
            socket.send_json(request)
            assert (
                socket.receive_json()["error"]["data"]["problem"]["code"] == "forbidden"
            )
    document = export_contracts(app, kinds=["openrpc"]).documents["openrpc"]
    assert all(
        not method["params"]
        for method in document["methods"]
        if method["name"] in {"view", "events.open"}
    )
