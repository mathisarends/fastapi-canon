from collections.abc import AsyncIterator
from functools import partial

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.sse import EventSourceResponse
from fastapi.testclient import TestClient
from fastmcp import FastMCP

from fastapi_canon import (
    Composition,
    Feature,
    Router,
    WebSocket,
    check_app,
    gate,
    inspect_app,
    public,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations import Mcp, McpMount, Peer
from tests.fixtures.webrtc import Viewer


@gate()
def allowed() -> bool:
    return True


def test_access_uses_the_effective_router_each_time_before_installation() -> None:
    def audit() -> None:
        pass

    child = Router(prefix="/projects", dependencies=[Depends(audit)])

    @child.get("/private", requires=[], include_in_schema=False)
    async def hidden() -> str:
        return "ok"

    @child.get("/updates", response_class=EventSourceResponse)
    async def updates() -> AsyncIterator[int]:
        yield 1

    bridge = APIRouter(prefix="/v1")
    bridge.include_router(child)
    feature = Feature(name="projects", routers=[bridge])
    app = FastAPI()
    original = list(app.routes)
    composition = Composition(features=[feature], prefix="/api")
    report = composition.check(app)
    assert [issue.code for issue in report.issues] == ["canon.access.E001"] * 2
    private, stream = report.issues
    assert "GET /api/v1/projects/private (hidden)" in private.message
    assert "test_access.py:" in private.locations[0]
    assert "GET /api/v1/projects/updates (updates)" in stream.message
    with pytest.raises(FeatureConfigurationError, match="requires=public"):
        composition.build(app)
    assert app.routes == original

    protected = Composition(
        features=[feature], router_factory=lambda: Router(requires=allowed)
    ).build(app)
    assert {op.gates for op in inspect_app(protected).operations} == {("allowed",)}
    assert not check_app(protected).has_errors
    assert composition.check(FastAPI()).issues == report.issues


def test_public_can_be_tightened_and_cumulative_gates_still_run() -> None:
    seen: list[str] = []

    @gate()
    def first() -> bool:
        seen.append("first")
        return True

    @gate()
    def second() -> bool:
        seen.append("second")
        return False

    child = Router(requires=first)

    @child.delete("/projects", requires=second)
    async def delete() -> None:
        pytest.fail("the second gate should deny this request")

    root = Router(requires=public, include=[child])

    @root.get("/live")
    async def live() -> str:
        return "ready"

    app = Composition(features=[Feature(name="api", routers=[root])]).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/live").json() == "ready"
        assert not seen
        assert client.delete("/projects").status_code == 403
    assert seen == ["first", "second"]
    operations = {op.path: op for op in inspect_app(app).operations}
    assert not operations["/live"].gates
    assert not operations["/live"].dependencies
    assert operations["/projects"].gates == ("first", "second")


def test_public_cannot_reopen_a_protected_parent_even_if_a_gate_follows() -> None:
    public_child = Router(requires=public)

    @public_child.get("/projects", requires=allowed)
    async def listing() -> str:
        return "ok"

    parent = Router(requires=allowed, include=[Router(include=[public_child])])

    @parent.get("/live", requires=public)
    async def live() -> str:
        return "ok"

    composition = Composition(features=[Feature(name="api", routers=[parent])])
    report = composition.check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.access.E002"] * 2
    with pytest.raises(FeatureConfigurationError, match="protected router"):
        composition.build(FastAPI())


def test_each_call_needs_access_even_after_a_protected_handshake() -> None:
    owner = Router(namespace="chat", websocket=WebSocket("/chat", requires=allowed))

    @owner.ws.method()
    async def read() -> int:
        return 1

    @owner.ws.stream()
    async def changes() -> AsyncIterator[int]:
        yield 1

    @owner.ws.method(requires=public)
    async def version() -> int:
        return 1

    feature = Feature(name="chat", routers=[owner])
    issues = Composition(features=[feature]).check(FastAPI()).issues
    assert len(issues) == 2
    assert all(issue.code == "canon.access.E001" for issue in issues)
    assert "chat.read" in issues[0].message
    assert "chat.changes" in issues[1].message


def test_shared_call_gates_do_not_admit_the_connection() -> None:
    member = Router(namespace="chat", requires=allowed)

    @member.ws.method()
    async def message() -> str:
        return "ok"

    feature = Feature(name="chat", routers=[member])
    [issue] = Composition(features=[feature]).check(FastAPI()).issues
    assert issue.code == "canon.access.E001"
    assert "handshake /ws" in issue.message
    assert "test_access.py:" in issue.message
    app = Composition(features=[feature], websocket=WebSocket(requires=public)).build(
        FastAPI()
    )
    assert not check_app(app).has_errors


def test_missing_access_covers_data_channels_and_routed_mcp_operations() -> None:
    router = Router(namespace="catalog")

    @router.socket("/echo")
    async def echo(message: str) -> str:
        return message

    @router.stream("/frames")
    async def frames() -> AsyncIterator[bytes]:
        yield b"frame"

    @router.webrtc("/view")
    async def view() -> AsyncIterator[Peer]:
        yield Viewer()

    @router.mcp.tool()
    async def play() -> str:
        return "ok"

    @router.mcp.prompt()
    async def suggest() -> str:
        return "play"

    @router.mcp.resource("movies://all")
    async def films() -> str:
        return "list"

    feature = Feature(name="media", routers=[router])
    report = Composition(features=[feature], mcp=Mcp()).check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.access.E001"] * 6
    messages = [issue.message for issue in report.issues]
    for name in ("echo", "frames", "catalog.view", "play", "suggest", "movies://all"):
        assert any(
            name in message and "test_access.py:" in message for message in messages
        )

    protected = Router(requires=allowed, include=[router])
    composition = Composition(
        features=[Feature(name="media", routers=[protected])], mcp=Mcp()
    )
    assert not composition.check(FastAPI()).has_errors


def test_native_routes_and_third_party_mounts_keep_their_own_conventions() -> None:
    native = APIRouter()
    native.get("/native")(lambda: "native")
    foreign = FastAPI()
    foreign.get("/")(lambda: "external")
    app = FastAPI()
    app.get("/health")(lambda: "healthy")
    app.mount("/external", foreign)
    feature = Feature(
        name="interop",
        routers=[Router(include=[native])],
        mcp_mounts=[McpMount(server=FastMCP("Third party"), namespace="third")],
    )
    composition = Composition(features=[feature], mcp=Mcp())
    assert not composition.check(app).has_errors
    composition.build(app)
    assert not check_app(app).has_errors

    later = Router()
    later.get("/later")(lambda: "later")
    app.include_router(later)
    [issue] = [i for i in check_app(app).issues if i.code == "canon.access.E001"]
    assert "/later" in issue.message


def test_callables_and_partial_handlers_report_the_implementation_site() -> None:
    class Probe:
        async def __call__(self) -> int:
            return 1

    async def health(value: str) -> str:
        return value

    router = Router()
    router.get("/probe", operation_id="probe")(Probe())
    router.get("/health", operation_id="health")(partial(health, "ok"))
    report = Composition(features=[Feature(name="probes", routers=[router])]).check(
        FastAPI()
    )
    assert [issue.code for issue in report.issues] == ["canon.access.E001"] * 2
    assert all("test_access.py:" in issue.locations[0] for issue in report.issues)


def test_shared_call_access_is_inherited_separately_from_handshake_access() -> None:
    child = Router(namespace="messages")

    @child.ws.method()
    async def read() -> str:
        return "ok"

    @child.ws.stream(requires=public)
    async def changes() -> AsyncIterator[int]:
        yield 1

    parent = Router(namespace="chat", requires=allowed, include=[child])
    feature = Feature(name="chat", routers=[parent])
    composition = Composition(features=[feature], websocket=WebSocket(requires=public))
    [issue] = composition.check(FastAPI()).issues
    assert issue.code == "canon.access.E002"
    assert "messages.changes" in issue.message


def test_a_protected_parent_rejects_public_sessions_and_mcp_operations() -> None:
    child = Router(namespace="media")

    @child.webrtc("/view", requires=public)
    async def view() -> AsyncIterator[Peer]:
        yield Viewer()

    @child.mcp.tool(requires=public)
    async def play() -> str:
        return "ok"

    @child.socket("/echo", requires=public)
    async def echo(message: str) -> str:
        return message

    parent = Router(requires=allowed, include=[child])
    composition = Composition(
        features=[Feature(name="media", routers=[parent])], mcp=Mcp()
    )
    issues = composition.check(FastAPI()).issues
    assert [issue.code for issue in issues] == ["canon.access.E002"] * 3
    for name in ("media.view", "play", "echo"):
        assert any(name in issue.message for issue in issues)
