import json
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Literal, NewType
from uuid import UUID

import pytest
from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel

from fastapi_canon import (
    Application,
    Error,
    Feature,
    Inject,
    Router,
    export_contracts,
    gate,
    inspect_app,
)
from fastapi_canon.contracts import ContractSelection
from fastapi_canon.integrations.webrtc import (
    Duplex,
    IceServer,
    Peer,
    PeerEvent,
    Receive,
    Send,
    WebRTC,
)
from fastapi_canon.testing import InMemorySocketFactory
from fastapi_canon.websockets import Socket
from fastapi_canon.websockets.codegen import TypeScriptClientOptions
from fastapi_canon.websockets.testing import HandshakeRejected
from tests.fixtures.webrtc import Viewer
from tests.fixtures.websocket_runtime import write_typescript_runtime


def test_directions_keep_the_wire_contract_from_the_server_perspective() -> None:
    router = Router()

    @router.webrtc("/talk", audio=Duplex(), video=Receive(), renegotiation=True)
    async def talk() -> AsyncIterator[Peer]:
        yield Viewer()

    @router.webrtc("/screen", video=Send())
    async def screen() -> AsyncIterator[Peer]:
        yield Viewer()

    app = Application(
        integrations=[WebRTC()], features=[Feature(name="media", routers=[router])]
    ).build(FastAPI())
    sessions = export_contracts(app).documents["webrtc"]["sessions"]
    assert {row["name"]: row["renegotiation"] for row in sessions} == {
        "talk": True,
        "screen": False,
    }
    assert {row["name"]: (row["audio"], row["video"]) for row in sessions} == {
        "talk": ("sendrecv", "recvonly"),
        "screen": ("inactive", "sendonly"),
    }


def test_nested_sessions_use_router_contracts_without_consuming_the_handler() -> None:
    class Busy(Exception):
        pass

    @gate()
    def permitted(ticket: int) -> bool:
        return ticket > 0

    busy = Error(error=Busy, code="busy", status=409)
    child = Router(namespace="media.trackers", prefix="/{ticket}", requires=permitted)
    parent = Router(prefix="/media", raises=[busy])
    parent.include_router(child, prefix="/live")

    @child.webrtc("/watch", name="video", video=Send())
    async def watch(ticket: int) -> AsyncIterator[Peer]:
        for peer in tuple[Peer, ...]():
            yield peer

    assert callable(watch)
    feature = Feature(name="renamable", routers=[parent])
    app = Application(integrations=[WebRTC()], prefix="/v1", features=[feature]).build(
        FastAPI()
    )
    (session,) = export_contracts(app).documents["webrtc"]["sessions"]
    assert session["feature"] == "renamable"
    assert session["name"] == "media.trackers.video"
    assert session["path"] == "/v1/media/live/{ticket}/watch"
    assert session["parameters"] == {"ticket": {"type": "integer"}}
    (operation,) = inspect_app(app).features[0].websocket_operations
    assert operation.operation_id == session["name"]
    assert operation.path == session["path"]
    assert any("permitted" in gate_name for gate_name in operation.gates)
    assert [error.code for error in operation.errors] == ["busy", "forbidden"]
    assert session["errors"] == [
        {"status": 409, "code": "busy", "title": "Busy", "closeCode": 1008},
        {"status": 403, "code": "forbidden", "title": "Forbidden", "closeCode": 1008},
    ]


class LiveSession(BaseModel):
    ice_servers: tuple[IceServer, ...]


def test_export_mounted_viewer_without_opening_peer_or_issuing_credentials() -> None:
    def unexpected_peer() -> Peer:
        raise AssertionError("Export opened a peer")

    camera_router = Router(namespace="assets")
    session_router = Router(namespace="sessions")

    @camera_router.webrtc("/cameras/{camera_id:int}", video=Send())
    async def watch(
        camera_id: int,
        quality: Literal["sd", "hd"],
        tags: Annotated[list[str] | None, Query(alias="tag")] = None,
    ) -> AsyncIterator[Peer]:
        yield unexpected_peer()

    @session_router.webrtc(
        "/sessions/{session_id}/video", offerer="browser", video=Send()
    )
    async def video(session_id: str) -> AsyncIterator[Peer]:
        yield unexpected_peer()

    def servers() -> list[IceServer]:
        raise AssertionError("Export requested credentials")

    cameras = Feature(name="cameras", routers=[camera_router])
    sessions = Feature(name="sessions", routers=[session_router])
    child = Application(
        features=[cameras, sessions],
        prefix="/v1",
        integrations=[WebRTC(ice_servers=servers, connection_timeout_seconds=15)],
    ).build(FastAPI())
    app = FastAPI()
    app.mount("/api", child)
    expected = {
        "feature": "cameras",
        "name": "assets.watch",
        "path": "/api/v1/cameras/{camera_id}",
        "subprotocol": "canon.webrtc.v1",
        "renegotiation": False,
        "parameters": {"camera_id": {"type": "integer"}},
        "query": {
            "quality": {
                "schema": {"type": "string", "enum": ["sd", "hd"]},
                "required": True,
            },
            "tag": {
                "schema": {
                    "anyOf": [
                        {"type": "array", "items": {"type": "string"}},
                        {"type": "null"},
                    ]
                },
                "required": False,
            },
        },
        "connectionTimeoutMs": 15000,
        "errors": [],
        "offerer": "peer",
        "audio": "inactive",
        "video": "sendonly",
    }
    for selection in (
        ContractSelection(features=(cameras,)),
        ContractSelection(features=("cameras",)),
        ContractSelection(paths=("/api/v1/cameras/{camera_id}",)),
    ):
        exported = export_contracts(app, kinds=("webrtc",), selection=selection)
        assert exported.documents == {"webrtc": {"sessions": [expected]}}
    documents = export_contracts(app).documents
    assert set(documents) == {"openapi", "webrtc"}
    routes = documents["webrtc"]["sessions"]
    assert len(routes) == 2
    assert "iceServers" not in json.dumps(routes)
    assert "browser" in [route["offerer"] for route in routes]


async def test_gate_and_ice_dependencies_supply_the_session_inputs() -> None:
    issued: list[str] = []

    @gate()
    def live_session(session_id: UUID) -> bool:
        return bool(session_id.int)

    def locator(region: Annotated[str, Query(alias="ice-region")]) -> str:
        return region

    def issue(region: Annotated[str, Depends(locator)]) -> list[IceServer]:
        issued.append(region)
        return []

    router = Router()

    @router.webrtc("/sessions/{session_id}/video", requires=live_session)
    async def video() -> AsyncIterator[Peer]:
        yield Viewer()

    app = Application(
        features=[Feature(name="sessions", routers=[router])],
        integrations=[WebRTC(ice_servers=issue)],
    ).build(FastAPI())
    (session,) = export_contracts(app).documents["webrtc"]["sessions"]
    assert issued == []
    assert session["parameters"] == {"session_id": {"type": "string", "format": "uuid"}}
    assert session["query"] == {
        "ice-region": {"schema": {"type": "string"}, "required": True}
    }

    path = "/sessions/00000000-0000-0000-0000-000000000001/video"
    async with InMemorySocketFactory(app) as connect:
        with pytest.raises(HandshakeRejected) as rejected:
            await connect(path)
        assert rejected.value.status_code == 422
        viewer = await connect(path + "?ice-region=eu")
        assert json.loads(await viewer.recv())["type"] == "session"
        assert issued == ["eu"]


def test_export_preserves_typed_ids_in_the_path_and_ice_query() -> None:
    TrackerId = NewType("TrackerId", int)
    RegionId = NewType("RegionId", str)
    router = Router()

    def issue(region_id: RegionId) -> list[IceServer]:
        return []

    @router.webrtc("/{tracker_id}/watch")
    async def watch(tracker_id: TrackerId) -> AsyncIterator[Peer]:
        yield Viewer()

    app = Application(
        features=[Feature(name="tracker", routers=[router])],
        integrations=[WebRTC(ice_servers=issue)],
    ).build(FastAPI())
    (session,) = export_contracts(app).documents["webrtc"]["sessions"]
    assert session["parameters"]["tracker_id"]["x-canon-brand"] == "TrackerId"
    assert session["query"]["region_id"]["schema"]["x-canon-brand"] == "RegionId"


def test_ice_provider_cannot_redefine_an_input() -> None:
    router = Router()

    def issue(quality: int) -> list[IceServer]:
        return []

    @router.webrtc("/view")
    async def watch(quality: str) -> AsyncIterator[Peer]:
        yield Viewer()

    app = Application(
        features=[Feature(name="tracker", routers=[router])],
        integrations=[WebRTC(ice_servers=issue)],
    ).build(FastAPI())
    with pytest.raises(ValueError, match="quality"):
        export_contracts(app)


def test_query_alias_cannot_hide_a_viewer_path_argument() -> None:
    router = Router()

    @router.webrtc("/live/{room}", video=Send())
    async def watch(
        room: str, other: Annotated[str, Query(alias="room")]
    ) -> AsyncIterator[Peer]:
        for peer in tuple[Peer, ...]():
            yield peer

    feature = Feature(name="live", routers=[router])
    app = Application(integrations=[WebRTC()], features=[feature]).build(FastAPI())
    with pytest.raises(ValueError, match="room"):
        export_contracts(app)


def test_export_includes_the_query_inputs_of_a_viewer_gate() -> None:
    @gate()
    def permitted(quality: Annotated[Literal["sd", "hd"], Query()] = "sd") -> bool:
        return bool(quality)

    router = Router()

    @router.webrtc("/live/{room}", video=Send(), requires=permitted)
    async def watch(room: str) -> AsyncIterator[Peer]:
        for peer in tuple[Peer, ...]():
            yield peer

    feature = Feature(name="live", routers=[router])
    app = Application(integrations=[WebRTC()], features=[feature]).build(FastAPI())
    (session,) = export_contracts(app).documents["webrtc"]["sessions"]
    assert session["name"] == "watch"
    assert session["query"] == {
        "quality": {
            "schema": {"type": "string", "enum": ["sd", "hd"], "default": "sd"},
            "required": False,
        }
    }


def test_generated_ice_servers_configure_a_browser_connection(tmp_path: Path) -> None:
    node = shutil.which("node")
    compiler = Path(__file__).parents[4] / "node_modules/typescript/bin/tsc"
    if node is None or not compiler.is_file():
        pytest.skip("Node.js and the installed TypeScript compiler are required")
    router = Router(namespace="live")

    @router.socket("/share")
    async def share(socket: Inject[Socket[PeerEvent, LiveSession]]) -> None:
        await socket.send(LiveSession(ice_servers=()))

    feature = Feature(name="live", routers=[router])
    app = Application(features=[feature]).build(FastAPI())
    document = export_contracts(app, kinds=["openrpc"]).openrpc
    assert document is not None
    write_typescript_runtime(
        document, tmp_path / "sdk", TypeScriptClientOptions(client_name="LiveClient")
    )
    consumer = tmp_path / "consumer.ts"
    consumer.write_text(
        """
        import type { IceServer, LiveClient } from "./sdk";
        declare const client: LiveClient;
        const stun: IceServer = { urls: "stun:stun.example.org" };
        // @ts-expect-error Credentials are omitted, never null.
        const invalid: IceServer = { ...stun, username: null, credential: null };
        async function view() {
            const socket = await client.live.share();
            const session = await socket.receive();
            // @ts-expect-error The wire name is not a TypeScript field.
            void session.ice_servers;
            return new RTCPeerConnection({ iceServers: session.iceServers });
        }
        """,
        encoding="utf-8",
    )
    compiled = subprocess.run(
        [
            node,
            str(compiler),
            "--strict",
            "--exactOptionalPropertyTypes",
            "--target",
            "ES2022",
            "--moduleResolution",
            "bundler",
            "--rewriteRelativeImportExtensions",
            "--module",
            "ESNext",
            "--lib",
            "ES2022,DOM,ESNext.Disposable",
            "--noEmit",
            str(consumer),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr


@pytest.mark.parametrize("nested", [False, True])
def test_webrtc_declared_after_feature_is_checked_and_mounted(nested: bool) -> None:
    router = Router(namespace="live")
    owner = Router(prefix="/media", include=[router]) if nested else router
    feature = Feature(name="streams", routers=[owner])
    path = "/media/watch" if nested else "/watch"

    @router.webrtc("/watch", video=Send())
    async def watch() -> AsyncIterator[Peer]:
        for peer in tuple[Peer, ...]():
            yield peer

    composition = Application(integrations=[WebRTC()], features=[feature])
    assert composition.integrations == (WebRTC(),)
    assert not composition.check(FastAPI()).issues
    disabled = composition.for_test(features=[feature], integrations=[])
    assert "webrtc" not in export_contracts(disabled.build(FastAPI())).documents
    for target in (composition, composition.for_test(features=[feature])):
        app = target.build(FastAPI())
        (operation,) = inspect_app(app).features[0].websocket_operations
        assert (operation.operation_id, operation.path) == ("live.watch", path)
        (session,) = export_contracts(app).documents["webrtc"]["sessions"]
        assert session["path"] == path
