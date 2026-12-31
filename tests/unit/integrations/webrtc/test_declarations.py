from collections.abc import AsyncIterator

import pytest
from dishka import Provider, Scope, provide
from fastapi import FastAPI, WebSocket

from fastapi_canon import Application, Error, Feature, Inject, Router, gate, inspect_app
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.webrtc import Duplex, IceServer, Peer, Send, WebRTC

trackers = Router(namespace="trackers")


@trackers.webrtc("/trackers/{tracker_id}", video=Send())
async def video(tracker_id: int, peer: Inject[Peer]) -> AsyncIterator[Peer]:
    yield peer


class Secrets:
    pass


@gate()
def trusted(secrets: Inject[Secrets]) -> bool:
    return isinstance(secrets, Secrets)


def issue_servers(secrets: Inject[Secrets]) -> list[IceServer]:
    return []


def viewers(*, secured: bool = False) -> Router:
    router = Router()
    router.webrtc("/view", requires=trusted if secured else ())(no_viewers)
    return router


async def no_viewers() -> AsyncIterator[Peer]:
    for peer in tuple[Peer, ...]():
        yield peer


def test_wire_directions_are_not_route_declarations() -> None:
    with pytest.raises(FeatureConfigurationError, match="Send"):
        Router().webrtc(
            "/live",
            video="sendonly",  # type: ignore[arg-type]  # Untyped callers can still pass strings.
        )(no_viewers)


def test_renegotiation_requires_explicit_opt_in() -> None:
    with pytest.raises(FeatureConfigurationError, match="renegotiation"):
        Router().webrtc(
            "/live",
            renegotiation="false",  # type: ignore[arg-type]  # Reject truthy configuration strings.
        )(no_viewers)


def test_session_requires_explicit_webrtc() -> None:
    app = Application(features=[Feature(name="video", routers=[trackers])])
    assert app.integrations == ()
    with pytest.raises(FeatureConfigurationError, match="Add WebRTC"):
        app.build()


def test_features_share_one_explicit_integration() -> None:
    calls = Router(namespace="calls")

    @calls.webrtc("/voice", audio=Duplex())
    async def voice(peer: Inject[Peer]) -> AsyncIterator[Peer]:
        yield peer

    composition = Application(
        integrations=[WebRTC()],
        features=[
            Feature(name="trackers", routers=[trackers]),
            Feature(name="calls", routers=[calls]),
        ],
    )
    assert composition.integrations == (WebRTC(),)


def test_for_test_can_disable_signaling() -> None:
    feature = Feature(name="trackers", routers=[trackers])
    isolated = Application(integrations=[WebRTC()], features=[feature]).for_test(
        features=["trackers"], integrations=[]
    )
    assert isolated.integrations == ()
    assert isolated.features[0].all_integrations == ()


def test_root_router_cannot_declare_webrtc_sessions() -> None:
    production = Application(
        integrations=[WebRTC()],
        features=[Feature(name="other", routers=[Router()])],
        router_factory=viewers,
    )
    with pytest.raises(FeatureConfigurationError, match="feature router"):
        production.build(FastAPI())


def test_session_names_must_be_unique_across_features() -> None:
    other = Router()
    other.webrtc("/second")(no_viewers)
    production = Application(
        integrations=[WebRTC()],
        features=[
            Feature(name="one", routers=[viewers()]),
            Feature(name="two", routers=[other]),
        ],
    )
    with pytest.raises(
        FeatureConfigurationError, match="Duplicate WebRTC session name"
    ):
        production.build(FastAPI())


@pytest.mark.parametrize("name", ["", "has space", "one..two", "vidéo"])
def test_invalid_session_name_fails_at_declaration(name: str) -> None:
    with pytest.raises(FeatureConfigurationError, match="is not an operation name"):
        Router().webrtc("/live", name=name)(no_viewers)


@pytest.mark.parametrize("name", ["front.door", "front-door", "_door"])
def test_session_name_accepts_the_names_of_other_transports(name: str) -> None:
    router = Router(namespace="cameras")
    router.webrtc("/live", name=name)(no_viewers)
    app = Application(
        integrations=[WebRTC()], features=[Feature(name="cameras", routers=[router])]
    ).build(FastAPI())
    (feature,) = inspect_app(app).features
    (operation,) = feature.websocket_operations
    assert operation.operation_id == f"cameras.{name}"


def test_missing_peer_dependency_fails_at_build_time() -> None:
    feature = Feature(name="trackers", routers=[trackers])
    report = Application(integrations=[WebRTC()], features=[feature]).check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.providers.E004"]
    assert [check.name for check in report.checks if check.status == "failed"] == [
        "providers.webrtc:trackers:/trackers/{tracker_id}"
    ]
    with pytest.raises(FeatureConfigurationError, match=r"cannot inject.*Peer"):
        Application(integrations=[WebRTC()], features=[feature]).build(FastAPI())


@pytest.mark.parametrize(
    ("owner", "composition"),
    [
        pytest.param(
            "gate or dependency",
            Application(
                integrations=[WebRTC()],
                features=[
                    Feature(
                        name="trackers",
                        routers=[viewers(secured=True)],
                    )
                ],
            ),
            id="gate",
        ),
        pytest.param(
            "gate or dependency",
            Application(
                integrations=[WebRTC()],
                router_factory=lambda: Router(requires=trusted),
                features=[
                    Feature(
                        name="trackers",
                        routers=[viewers()],
                    )
                ],
            ),
            id="root-gate",
        ),
        pytest.param(
            "ICE provider",
            Application(
                features=[
                    Feature(
                        name="trackers",
                        routers=[viewers()],
                    )
                ],
                integrations=[WebRTC(ice_servers=issue_servers)],
            ),
            id="ice-provider",
        ),
    ],
)
def test_missing_admission_service_fails_at_build_time(
    owner: str, composition: Application
) -> None:
    report = composition.check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.providers.E004"]
    assert [check.name for check in report.checks if check.status == "failed"] == [
        "providers.webrtc:trackers:/view"
    ]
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

    feature = Feature(name="viewers", routers=[trackers])
    composition = Application(
        integrations=[WebRTC()], prefix=prefix, features=[feature]
    )
    with pytest.raises(FeatureConfigurationError, match="Duplicate WebSocket path"):
        composition.build(app)


def test_turn_requires_credentials() -> None:
    with pytest.raises(ValueError, match="TURN requires"):
        IceServer(urls="turns:relay.test:443?transport=tcp")


def test_inherited_error_must_fit_a_close_reason() -> None:
    busy = Error(error=TimeoutError, code="a" * 124, status=503)
    parent = Router(raises=[busy], include=[viewers()])
    feature = Feature(name="trackers", routers=[parent])
    with pytest.raises(FeatureConfigurationError, match="123"):
        Application(integrations=[WebRTC()], features=[feature]).build(FastAPI())


@pytest.mark.parametrize("seconds", [0, float("inf"), float("nan")])
def test_connection_deadline_must_be_finite_and_positive(seconds: float) -> None:
    with pytest.raises(FeatureConfigurationError, match="timeout"):
        WebRTC(connection_timeout_seconds=seconds)


def test_failed_provider_graph_skips_the_session_check() -> None:
    class Broken(Provider):
        @provide(scope=Scope.APP)
        def dependency(self, missing: Secrets) -> str:
            return "unused"

    feature = Feature(name="trackers", routers=[viewers()], providers=[Broken])
    report = Application(integrations=[WebRTC()], features=[feature]).check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.providers.E001"]
    assert {check.name: check.status for check in report.checks}[
        "providers.webrtc:trackers:/view"
    ] == "skipped"
