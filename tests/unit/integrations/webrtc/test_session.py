from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI, WebSocket

from fastapi_canon import Composition, Feature, Inject
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.webrtc import IceServer, Peer, WebRTC, session


@session("/trackers/{tracker_id}", video="sendonly")
async def video(tracker_id: int, peer: Inject[Peer]) -> AsyncIterator[Peer]:
    yield peer


def test_feature_cannot_enable_signaling_on_its_own() -> None:
    feature = Feature(name="trackers", integrations=[video])
    with pytest.raises(FeatureConfigurationError, match="WebRTC"):
        Composition(features=[feature]).build(FastAPI())


def test_missing_peer_dependency_fails_at_build_time() -> None:
    feature = Feature(name="trackers", integrations=[video])
    with pytest.raises(FeatureConfigurationError, match=r"cannot inject.*Peer"):
        Composition(features=[feature], integrations=[WebRTC()]).build(FastAPI())


def test_signaling_cannot_shadow_existing_websocket() -> None:
    app = FastAPI()

    @app.websocket("/trackers/{device}")
    async def device(socket: WebSocket) -> None:
        await socket.close()

    feature = Feature(name="viewers", integrations=[video])
    composition = Composition(features=[feature], integrations=[WebRTC()])
    with pytest.raises(FeatureConfigurationError, match="Duplicate WebSocket path"):
        composition.build(app)


def test_turn_requires_credentials() -> None:
    with pytest.raises(ValueError, match="TURN requires"):
        IceServer(urls="turns:relay.test:443?transport=tcp")


@pytest.mark.parametrize("seconds", [0, float("inf"), float("nan")])
def test_connection_deadline_must_be_finite_and_positive(seconds: float) -> None:
    with pytest.raises(FeatureConfigurationError, match="timeout"):
        WebRTC(connection_timeout_seconds=seconds)
