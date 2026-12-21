from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI, WebSocket

from fastapi_canon import APIRouter, Composition, Feature, Inject, gate
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations
from fastapi_canon.integrations.webrtc import IceServer, Peer, WebRTC, webrtc


@webrtc("/trackers/{tracker_id}", video="sendonly")
async def video(tracker_id: int, peer: Inject[Peer]) -> AsyncIterator[Peer]:
    yield peer


class Secrets:
    pass


@gate
def trusted(secrets: Inject[Secrets]) -> bool:
    return isinstance(secrets, Secrets)


def issue_servers(secrets: Inject[Secrets]) -> list[IceServer]:
    return []


async def no_viewers() -> AsyncIterator[Peer]:
    for peer in tuple[Peer, ...]():
        yield peer


def test_features_share_one_default_integration() -> None:
    @webrtc("/voice", audio="sendrecv")
    async def voice(peer: Inject[Peer]) -> AsyncIterator[Peer]:
        yield peer

    composition = Composition(
        features=[
            Feature(name="trackers", integrations=FeatureIntegrations(webrtc=[video])),
            Feature(name="calls", integrations=FeatureIntegrations(webrtc=[voice])),
        ]
    )
    assert composition.integrations.enabled == (WebRTC(),)


def test_for_test_can_disable_automatic_signaling() -> None:
    feature = Feature(name="trackers", integrations=FeatureIntegrations(webrtc=[video]))
    isolated = Composition(features=[feature]).for_test(
        features=["trackers"], integrations=AppIntegrations()
    )
    assert isolated.integrations.enabled == ()
    assert isolated.features[0].integrations.parts == ()


def test_missing_peer_dependency_fails_at_build_time() -> None:
    feature = Feature(name="trackers", integrations=FeatureIntegrations(webrtc=[video]))
    with pytest.raises(FeatureConfigurationError, match=r"cannot inject.*Peer"):
        Composition(features=[feature]).build(FastAPI())


@pytest.mark.parametrize(
    ("owner", "composition"),
    [
        pytest.param(
            "gate or dependency",
            Composition(
                features=[
                    Feature(
                        name="trackers",
                        integrations=FeatureIntegrations(
                            webrtc=[webrtc("/view", requires=trusted)(no_viewers)]
                        ),
                    )
                ]
            ),
            id="gate",
        ),
        pytest.param(
            "gate or dependency",
            Composition(
                router_factory=lambda: APIRouter(requires=trusted),
                features=[
                    Feature(
                        name="trackers",
                        integrations=FeatureIntegrations(
                            webrtc=[webrtc("/view")(no_viewers)]
                        ),
                    )
                ],
            ),
            id="root-gate",
        ),
        pytest.param(
            "ICE provider",
            Composition(
                features=[
                    Feature(
                        name="trackers",
                        integrations=FeatureIntegrations(
                            webrtc=[webrtc("/view")(no_viewers)]
                        ),
                    )
                ],
                integrations=AppIntegrations(webrtc=WebRTC(ice_servers=issue_servers)),
            ),
            id="ice-provider",
        ),
    ],
)
def test_missing_admission_service_fails_at_build_time(
    owner: str, composition: Composition
) -> None:
    with pytest.raises(
        FeatureConfigurationError, match=rf"{owner} at '/view' cannot inject.*Secrets"
    ):
        composition.build(FastAPI())


@pytest.mark.parametrize("prefix", ["", "/api/v1"])
def test_signaling_cannot_shadow_existing_websocket(prefix: str) -> None:
    app = FastAPI()

    @app.websocket(f"{prefix}/trackers/{{device}}")
    async def device(socket: WebSocket) -> None:
        await socket.close()

    feature = Feature(name="viewers", integrations=FeatureIntegrations(webrtc=[video]))
    composition = Composition(prefix=prefix, features=[feature])
    with pytest.raises(FeatureConfigurationError, match="Duplicate WebSocket path"):
        composition.build(app)


def test_turn_requires_credentials() -> None:
    with pytest.raises(ValueError, match="TURN requires"):
        IceServer(urls="turns:relay.test:443?transport=tcp")


@pytest.mark.parametrize("seconds", [0, float("inf"), float("nan")])
def test_connection_deadline_must_be_finite_and_positive(seconds: float) -> None:
    with pytest.raises(FeatureConfigurationError, match="timeout"):
        WebRTC(connection_timeout_seconds=seconds)
