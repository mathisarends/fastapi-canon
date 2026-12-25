import json
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Literal

import pytest
from fastapi import FastAPI, Query
from pydantic import BaseModel

from fastapi_canon import (
    Bundle,
    Composition,
    Feature,
    Inject,
    Router,
    export_contracts,
    gate,
)
from fastapi_canon.contracts import ContractSelection
from fastapi_canon.integrations.webrtc import (
    IceServer,
    Peer,
    PeerEvent,
    WebRTC,
    webrtc,
)
from fastapi_canon.websockets import Socket
from fastapi_canon.websockets.codegen import (
    TypeScriptClientOptions,
    generate_typescript_client,
)


class LiveSession(BaseModel):
    ice_servers: tuple[IceServer, ...]


def test_export_mounted_viewer_without_opening_peer_or_issuing_credentials() -> None:
    def unexpected_peer() -> Peer:
        raise AssertionError("Export opened a peer")

    @webrtc("/cameras/{camera_id:int}", video="sendonly")
    async def watch(
        camera_id: int,
        quality: Literal["sd", "hd"],
        tags: Annotated[list[str] | None, Query(alias="tag")] = None,
    ) -> AsyncIterator[Peer]:
        yield unexpected_peer()

    @webrtc("/sessions/{session_id}/video", offerer="browser", video="sendonly")
    async def video(session_id: str) -> AsyncIterator[Peer]:
        yield unexpected_peer()

    def servers() -> list[IceServer]:
        raise AssertionError("Export requested credentials")

    cameras = Feature(name="cameras", webrtc=[watch])
    sessions = Feature(name="sessions", webrtc=[video])
    bundle = Bundle(name="viewer", features=[cameras])
    child = Composition(
        features=[sessions],
        bundles=[bundle],
        prefix="/v1",
        webrtc=WebRTC(ice_servers=servers, connection_timeout_seconds=15),
    ).build(FastAPI())
    app = FastAPI()
    app.mount("/api", child)
    expected = {
        "feature": "cameras",
        "name": "watch",
        "path": "/api/v1/cameras/{camera_id}",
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
        "offerer": "peer",
        "audio": "inactive",
        "video": "sendonly",
    }
    for selection in (
        ContractSelection(features=(cameras,)),
        ContractSelection(bundles=(bundle,)),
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


def test_query_alias_cannot_hide_a_viewer_path_argument() -> None:
    @webrtc("/live/{room}", video="sendonly")
    async def watch(
        room: str, other: Annotated[str, Query(alias="room")]
    ) -> AsyncIterator[Peer]:
        for peer in tuple[Peer, ...]():
            yield peer

    feature = Feature(name="live", webrtc=[watch])
    app = Composition(features=[feature]).build(FastAPI())
    with pytest.raises(ValueError, match="room"):
        export_contracts(app)


def test_export_includes_the_query_inputs_of_a_viewer_gate() -> None:
    @gate()
    def permitted(quality: Annotated[Literal["sd", "hd"], Query()] = "sd") -> bool:
        return bool(quality)

    @webrtc("/live/{room}", video="sendonly", requires=permitted)
    async def watch(room: str) -> AsyncIterator[Peer]:
        for peer in tuple[Peer, ...]():
            yield peer

    feature = Feature(name="live", webrtc=[watch])
    app = Composition(features=[feature]).build(FastAPI())
    (session,) = export_contracts(app).documents["webrtc"]["sessions"]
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
    app = Composition(features=[feature]).build(FastAPI())
    document = export_contracts(app, kinds=["openrpc"]).openrpc
    assert document is not None
    generate_typescript_client(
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
            return new RTCPeerConnection({ iceServers: session.ice_servers });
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
