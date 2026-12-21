import json
from collections.abc import AsyncIterator

from fastapi import FastAPI

from fastapi_canon import Bundle, Composition, Feature, export_contracts
from fastapi_canon.contracts import ContractSelection
from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations
from fastapi_canon.integrations.webrtc import IceServer, Peer, WebRTC, webrtc


def test_export_mounted_viewer_without_opening_peer_or_issuing_credentials() -> None:
    def unexpected_peer() -> Peer:
        raise AssertionError("Export opened a peer")

    @webrtc("/cameras/{camera_id:int}", video="sendonly")
    async def watch(camera_id: int) -> AsyncIterator[Peer]:
        yield unexpected_peer()

    @webrtc("/sessions/{session_id}/video", offerer="browser", video="sendonly")
    async def video(session_id: str) -> AsyncIterator[Peer]:
        yield unexpected_peer()

    def servers() -> list[IceServer]:
        raise AssertionError("Export requested credentials")

    cameras = Feature(name="cameras", integrations=FeatureIntegrations(webrtc=[watch]))
    sessions = Feature(
        name="sessions", integrations=FeatureIntegrations(webrtc=[video])
    )
    bundle = Bundle(name="viewer", features=[cameras])
    child = Composition(
        features=[sessions],
        bundles=[bundle],
        prefix="/v1",
        integrations=AppIntegrations(webrtc=WebRTC(ice_servers=servers)),
    ).build(FastAPI())
    app = FastAPI()
    app.mount("/api", child)
    expected = {
        "feature": "cameras",
        "name": "watch",
        "path": "/api/v1/cameras/{camera_id}",
        "parameters": {"camera_id": {"type": "integer"}},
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
