import json
from collections.abc import AsyncIterator
from typing import Annotated, Literal

import pytest
from fastapi import FastAPI, Query

from fastapi_canon import Bundle, Composition, Feature, export_contracts, gate
from fastapi_canon.contracts import ContractSelection
from fastapi_canon.integrations.webrtc import IceServer, Peer, WebRTC, webrtc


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
    @gate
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
