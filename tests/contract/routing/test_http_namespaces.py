from collections.abc import AsyncIterator

from fastapi import APIRouter, FastAPI

from fastapi_canon import (
    Application,
    Feature,
    Inject,
    Router,
    export_contracts,
    inspect_app,
)
from fastapi_canon.integrations.mcp import Mcp
from fastapi_canon.integrations.webrtc import Peer, WebRTC
from fastapi_canon.websockets import Socket


def _operation_ids(app: FastAPI) -> dict[str, str]:
    return {
        path: operation["operationId"]
        for path, item in app.openapi()["paths"].items()
        for operation in item.values()
    }


def test_children_extend_the_parent_namespace_on_every_transport() -> None:
    members = Router(prefix="/{project_id}/members", namespace="members")
    mcp = members.mcp

    @members.get("/", name="list")
    async def list_members(project_id: int) -> list[int]:
        return [project_id]

    @members.sse.get("/events")
    async def events() -> AsyncIterator[int]:
        yield 1

    @members.ws.method()
    async def count() -> int:
        return 3

    @members.ws.stream()
    async def joined() -> AsyncIterator[int]:
        yield 1

    @members.socket("/chat", name="talk")
    async def chat(socket: Inject[Socket]) -> None:
        await socket.send(await socket.receive())

    @members.stream("/avatar", name="frames")
    async def avatar() -> AsyncIterator[bytes]:
        yield b"frame"

    @members.webrtc("/live", name="video")
    async def live() -> AsyncIterator[Peer]:
        yield Peer()

    @mcp.tool()
    async def invite(name: str) -> str:
        return name

    projects = Router(prefix="/projects", namespace="projects", include=[members])
    app = Application(
        features=[Feature(name="projects", routers=[projects])],
        integrations=[WebRTC(), Mcp()],
    ).build(FastAPI())

    contracts = export_contracts(app)
    openrpc = contracts.openrpc
    assert openrpc is not None
    assert _operation_ids(app) == {
        "/projects/{project_id}/members/": "projects.members.list",
        "/projects/{project_id}/members/events": "projects.members.events",
    }
    assert [method["name"] for method in openrpc["methods"]] == [
        "projects.members.count"
    ]
    assert [stream["name"] for stream in openrpc["x-canon-streams"]] == [
        "projects.members.joined"
    ]
    assert [socket["name"] for socket in openrpc["x-canon-sockets"]] == [
        "projects.members.talk"
    ]
    assert [stream["name"] for stream in openrpc["x-canon-binary-streams"]] == [
        "projects.members.frames"
    ]
    (feature,) = inspect_app(app).features
    assert [operation.name for operation in feature.mcp_operations] == [
        "projects_members_invite"
    ]
    assert {operation.operation_id for operation in feature.websocket_operations} == {
        "projects.members.count",
        "projects.members.joined",
        "projects.members.talk",
        "projects.members.frames",
        "projects.members.video",
    }


def test_children_without_a_namespace_take_the_parent_namespace() -> None:
    settings = Router(prefix="/settings")

    @settings.get("/")
    async def read() -> int:
        return 1

    @settings.ws.method()
    async def reset() -> None:
        return None

    projects = Router(prefix="/projects", namespace="projects", include=[settings])
    app = Application(features=[Feature(name="projects", routers=[projects])]).build(
        FastAPI()
    )

    openrpc = export_contracts(app).openrpc
    assert openrpc is not None
    assert _operation_ids(app) == {"/projects/settings/": "projects.read"}
    assert [method["name"] for method in openrpc["methods"]] == ["projects.reset"]


def test_namespaces_reach_grandchildren_through_plain_routers() -> None:
    members = Router(namespace="members")
    plain = APIRouter()
    plain.include_router(members)
    projects = Router(namespace="projects", include=[plain])
    api = Router(namespace="v1", include=[projects])

    @members.get("/members")
    async def late() -> int:
        return 1

    app = FastAPI()
    app.include_router(api)

    assert _operation_ids(app) == {"/members": "v1.projects.members.late"}


def test_explicit_operation_ids_ignore_the_parent_namespace() -> None:
    members = Router(namespace="members")

    @members.get("/members", operation_id="team.list")
    async def list_members() -> list[int]:
        return []

    app = FastAPI()
    app.include_router(Router(namespace="projects", include=[members]))

    assert _operation_ids(app) == {"/members": "team.list"}
