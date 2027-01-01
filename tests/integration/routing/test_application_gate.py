from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from fastapi import APIRouter, FastAPI, WebSocket as NativeWebSocket
from fastapi.testclient import TestClient
from starlette.requests import HTTPConnection, Request
from starlette.responses import PlainTextResponse
from starlette.testclient import WebSocketDenialResponse

from fastapi_canon import (
    Application,
    Error,
    Feature,
    Inject,
    Router,
    WebSocket,
    authenticated,
    gate,
    inspect_app,
    public,
)
from fastapi_canon.composition import installed_components
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.integrations.mcp import Mcp
from fastapi_canon.integrations.webrtc import Peer, Send, WebRTC
from fastapi_canon.routing import Requirements
from fastapi_canon.websockets import Socket
from tests.fixtures.webrtc import Viewer


class LoginRequired(Exception):
    pass


class DeviceRequired(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Account:
    name: str


@dataclass(frozen=True, slots=True)
class Device:
    serial: str


login_required = Error(error=LoginRequired, status=401, code="login_required")
device_required = Error(error=DeviceRequired, status=401, code="device_required")


@authenticated(denied=login_required)
async def signed_in(connection: HTTPConnection) -> Account:
    name = connection.cookies.get("access")
    if not name:
        raise LoginRequired
    return Account(name)


@authenticated(denied=device_required)
async def device_access(connection: HTTPConnection) -> Device:
    serial = connection.headers.get("x-device")
    if not serial:
        raise DeviceRequired
    return Device(serial)


@gate(requires=signed_in)
def admin(user: Inject[Account]) -> bool:
    return user.name == "root"


def _build(*routers: APIRouter, requires: Requirements = signed_in) -> FastAPI:
    feature = Feature(name="projects", routers=routers)
    return Application(features=[feature], requires=requires).build()


def _gates(app: FastAPI) -> dict[str, tuple[str, ...]]:
    return {
        operation.path: operation.gates for operation in inspect_app(app).operations
    }


def _signed_in(app: FastAPI) -> TestClient:
    client = TestClient(app)
    client.cookies.set("access", "ada")
    return client


def _call(client: TestClient, path: str, method: str) -> dict[str, object]:
    with client.websocket_connect(path) as socket:
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": method})
        reply: dict[str, object] = socket.receive_json()
        return reply


def test_route_without_requires_takes_the_application_gate() -> None:
    router = Router()

    @router.get("/projects")
    async def projects(user: Inject[Account]) -> str:
        return user.name

    app = _build(router)

    assert TestClient(app).get("/projects").status_code == 401
    assert _signed_in(app).get("/projects").json() == "ada"


def test_route_gate_replaces_the_application_gate() -> None:
    router = Router()

    @router.get("/devices", requires=device_access)
    async def devices(device: Inject[Device]) -> str:
        return device.serial

    app = _build(router)

    assert TestClient(app).get("/devices", headers={"x-device": "a1"}).json() == "a1"
    assert _gates(app) == {"/devices": ("device_access",)}


def test_router_gate_replaces_the_application_gate() -> None:
    router = Router(requires=device_access)

    @router.get("/devices")
    async def devices() -> str:
        return "devices"

    app = _build(router)

    assert TestClient(app).get("/devices", headers={"x-device": "a1"}).json() == (
        "devices"
    )
    assert _gates(app) == {"/devices": ("device_access",)}


def test_public_route_stays_open() -> None:
    router = Router()

    @router.post("/login", requires=public)
    async def login() -> str:
        return "token"

    @router.get("/me")
    async def me() -> str:
        return "me"

    app = _build(router)
    client = TestClient(app)

    assert client.post("/login").json() == "token"
    assert client.get("/me").status_code == 401
    assert _gates(app) == {"/login": (), "/me": ("signed_in",)}


def test_public_router_keeps_every_route_open() -> None:
    router = Router(requires=public)

    @router.get("/health")
    async def health() -> str:
        return "ok"

    app = _build(router)

    assert TestClient(app).get("/health").json() == "ok"
    assert _gates(app) == {"/health": ()}


def test_included_routers_take_the_application_gate_unless_they_declare_access() -> (
    None
):
    open_child = Router(prefix="/open", requires=public)
    plain_child = Router(prefix="/plain")
    parent = Router(prefix="/api", include=[open_child, plain_child])

    @open_child.get("/status")
    async def status() -> str:
        return "ok"

    @plain_child.get("/items")
    async def items() -> str:
        return "items"

    app = _build(parent)
    client = TestClient(app)

    assert client.get("/api/open/status").json() == "ok"
    assert client.get("/api/plain/items").status_code == 401
    assert _gates(app) == {"/api/open/status": (), "/api/plain/items": ("signed_in",)}


def test_plain_fastapi_router_takes_the_application_gate() -> None:
    router = APIRouter()

    @router.get("/legacy")
    async def legacy() -> str:
        return "legacy"

    app = _build(router)

    assert TestClient(app).get("/legacy").status_code == 401
    assert _signed_in(app).get("/legacy").json() == "legacy"


def test_application_without_requires_leaves_routes_open() -> None:
    router = Router()

    @router.get("/projects")
    async def projects() -> str:
        return "projects"

    @router.post("/login", requires=public)
    async def login() -> str:
        return "token"

    feature = Feature(name="projects", routers=[router])
    app = Application(features=[feature]).build()
    client = TestClient(app)

    assert client.get("/projects").json() == "projects"
    assert client.post("/login").json() == "token"
    assert inspect_app(app).features[0].operations[1].dependencies == ()


def test_routers_are_not_changed_for_other_applications() -> None:
    router = Router()

    @router.get("/projects")
    async def projects() -> str:
        return "projects"

    feature = Feature(name="projects", routers=[router])
    protected = Application(features=[feature], requires=signed_in).build()
    unprotected = Application(features=[feature]).build()

    assert TestClient(protected).get("/projects").status_code == 401
    assert TestClient(unprotected).get("/projects").json() == "projects"


def test_application_gate_is_documented_in_openapi() -> None:
    router = Router()

    @router.get("/projects")
    async def projects() -> str:
        return "projects"

    @router.post("/login", requires=public)
    async def login() -> str:
        return "token"

    paths = _build(router).openapi()["paths"]

    assert "401" in paths["/projects"]["get"]["responses"]
    assert "401" not in paths["/login"]["post"]["responses"]


def test_inspection_names_the_application_as_the_origin() -> None:
    router = Router()

    @router.get("/projects")
    async def projects() -> str:
        return "projects"

    operation = inspect_app(_build(router)).operations[0]

    assert operation.gates == ("signed_in",)
    assert operation.dependencies[0].origin == "application.requires"
    assert [(item.code, item.origin) for item in operation.errors] == [
        ("login_required", "application.requires")
    ]


def test_for_test_selects_the_declared_feature() -> None:
    router = Router()

    @router.get("/projects")
    async def projects(user: Inject[Account]) -> str:
        return user.name

    feature = Feature(name="projects", routers=[router])
    application = Application(features=[feature], requires=signed_in)
    app = (
        application.for_test(features=[feature])
        .override(signed_in.returning(Account("ada")))
        .build()
    )

    assert TestClient(app).get("/projects").json() == "ada"


def test_installed_components_are_the_declared_ones() -> None:
    child = Router(prefix="/child")
    parent = Router(include=[child])

    @child.get("/items")
    async def items() -> str:
        return "items"

    feature = Feature(name="projects", routers=[parent])
    app = Application(features=[feature], requires=signed_in).build()
    components = installed_components(app)

    assert any(item is feature for item in components)
    assert any(item is parent for item in components)
    assert any(item is child for item in components)


def test_application_accepts_several_gates() -> None:
    router = Router()

    @router.get("/admin")
    async def dashboard() -> str:
        return "admin"

    app = _build(router, requires=[signed_in, admin])
    root = TestClient(app)
    root.cookies.set("access", "root")

    assert _signed_in(app).get("/admin").status_code == 403
    assert root.get("/admin").json() == "admin"


def test_public_below_a_router_gate_is_rejected() -> None:
    router = Router(requires=signed_in)

    with pytest.raises(ConfigurationError, match="combines requires=public"):
        router.post("/login", requires=public)


def test_public_router_below_a_router_gate_is_rejected_on_build() -> None:
    child = Router(prefix="/open", requires=public)
    parent = Router(requires=signed_in, include=[child])

    @child.get("/status")
    async def status() -> str:
        return "ok"

    feature = Feature(name="projects", routers=[parent])

    with pytest.raises(FeatureConfigurationError, match="combines requires=public"):
        Application(features=[feature]).build()


def test_public_cannot_be_combined_or_overridden() -> None:
    with pytest.raises(ConfigurationError, match="cannot be combined"):
        _ = public & signed_in
    with pytest.raises(ConfigurationError, match="cannot be combined"):
        _ = signed_in | public
    with pytest.raises(ConfigurationError, match="cannot be combined"):
        Router(requires=[public, signed_in])
    with pytest.raises(ConfigurationError, match="cannot be combined"):
        public.returning("anyone")


def test_application_rejects_public_as_its_gate() -> None:
    with pytest.raises(FeatureConfigurationError, match="Leave requires= out"):
        Application(requires=public)


def test_native_websocket_route_cannot_take_the_application_gate() -> None:
    router = Router()

    @router.websocket("/native")
    async def native(socket: NativeWebSocket) -> None:
        await socket.accept()

    feature = Feature(name="projects", routers=[router])

    with pytest.raises(ConfigurationError, match="Native WebSocket route '/native'"):
        Application(features=[feature], requires=signed_in)


def test_starlette_route_cannot_take_the_application_gate() -> None:
    router = APIRouter()

    async def raw(request: Request) -> PlainTextResponse:
        return PlainTextResponse("raw")

    router.add_route("/raw", raw)
    feature = Feature(name="projects", routers=[router])

    with pytest.raises(ConfigurationError, match="Route '/raw' cannot take"):
        Application(features=[feature], requires=signed_in)


def test_native_websocket_route_on_a_public_router_stays_open() -> None:
    router = Router(requires=public)

    @router.websocket("/native")
    async def native(socket: NativeWebSocket) -> None:
        await socket.accept()
        await socket.send_text("hello")
        await socket.close()

    with TestClient(_build(router)).websocket_connect("/native") as socket:
        assert socket.receive_text() == "hello"


def test_event_stream_takes_the_application_gate() -> None:
    router = Router()

    @router.sse.get("/ticks")
    async def ticks() -> AsyncIterator[int]:
        yield 1

    app = _build(router)

    assert TestClient(app).get("/ticks").status_code == 401
    assert _signed_in(app).get("/ticks").status_code == 200


def test_socket_route_takes_the_application_gate_at_the_handshake() -> None:
    router = Router()

    @router.socket("/live")
    async def live(socket: Inject[Socket]) -> None:
        await socket.send("ready")

    @router.socket("/ticker", requires=public)
    async def ticker(socket: Inject[Socket]) -> None:
        await socket.send("tick")

    app = _build(router)

    with (
        pytest.raises(WebSocketDenialResponse) as denied,
        TestClient(app).websocket_connect("/live"),
    ):
        pytest.fail("The handshake was accepted")
    assert denied.value.status_code == 401
    with _signed_in(app).websocket_connect("/live") as socket:
        assert socket.receive_text() == "ready"
    with TestClient(app).websocket_connect("/ticker") as socket:
        assert socket.receive_text() == "tick"


def test_router_connection_takes_the_application_gate_at_the_handshake() -> None:
    router = Router(websocket=WebSocket("/calls"))

    @router.ws.method()
    async def me(user: Inject[Account]) -> str:
        return user.name

    app = _build(router)

    with (
        pytest.raises(WebSocketDenialResponse) as denied,
        TestClient(app).websocket_connect("/calls"),
    ):
        pytest.fail("The handshake was accepted")
    assert denied.value.status_code == 401
    assert _call(_signed_in(app), "/calls", "me")["result"] == "ada"


def test_operations_on_the_application_connection_take_the_application_gate() -> None:
    router = Router(namespace="chat")

    @router.ws.method()
    async def me(user: Inject[Account]) -> str:
        return user.name

    @router.ws.method(requires=public)
    async def ping() -> str:
        return "pong"

    app = _build(router)
    operations = inspect_app(app).features[0].websocket_operations

    assert {item.operation_id: item.gates for item in operations} == {
        "chat.me": ("signed_in",),
        "chat.ping": (),
    }
    assert _call(TestClient(app), "/ws", "chat.ping")["result"] == "pong"
    assert "error" in _call(TestClient(app), "/ws", "chat.me")
    assert _call(_signed_in(app), "/ws", "chat.me")["result"] == "ada"


def test_public_operation_below_a_router_gate_is_rejected() -> None:
    router = Router(namespace="chat", requires=signed_in)

    @router.ws.method(requires=public)
    async def ping() -> str:
        return "pong"

    feature = Feature(name="chat", routers=[router])

    with pytest.raises(ConfigurationError, match="combines requires=public"):
        Application(features=[feature])


def test_mcp_operations_take_the_application_gate() -> None:
    router = Router(namespace="catalog")

    @router.mcp.tool()
    async def reorder(user: Inject[Account]) -> str:
        return user.name

    @router.mcp.tool(requires=public)
    async def search() -> str:
        return "found"

    feature = Feature(name="catalog", routers=[router])
    app = Application(
        features=[feature], integrations=[Mcp()], requires=signed_in
    ).build()
    operations = inspect_app(app).features[0].mcp_operations

    assert {item.name: item.gates for item in operations} == {
        "catalog_reorder": ("signed_in",),
        "catalog_search": (),
    }


def test_webrtc_sessions_take_the_application_gate() -> None:
    router = Router()

    @router.webrtc("/screen", video=Send())
    async def screen() -> AsyncIterator[Peer]:
        yield Viewer()

    @router.webrtc("/lobby", video=Send(), requires=public)
    async def lobby() -> AsyncIterator[Peer]:
        yield Viewer()

    feature = Feature(name="media", routers=[router])
    app = Application(
        features=[feature], integrations=[WebRTC()], requires=signed_in
    ).build()
    operations = inspect_app(app).features[0].websocket_operations

    assert {item.operation_id: item.gates for item in operations} == {
        "screen": ("signed_in",),
        "lobby": (),
    }
    with (
        pytest.raises(WebSocketDenialResponse) as denied,
        TestClient(app).websocket_connect("/screen"),
    ):
        pytest.fail("The handshake was accepted")
    assert denied.value.status_code == 401
