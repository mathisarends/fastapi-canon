import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from time import time
from typing import Annotated

import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.exceptions import NoFactoryError
from dishka.integrations.fastapi import setup_dishka
from fastapi import Depends, FastAPI, WebSocketDisconnect
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.requests import HTTPConnection
from starlette.testclient import WebSocketDenialResponse
from websockets import Subprotocol
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from fastapi_canon import (
    Application,
    Error,
    Feature,
    Inject,
    Router,
    authenticated,
    gate,
)
from fastapi_canon.integrations.webrtc import (
    Answer,
    ConnectionState,
    Duplex,
    IceCandidate,
    IceComplete,
    IceServer,
    Offer,
    Peer,
    PeerEvent,
    Send,
    WebRTC,
)
from fastapi_canon.testing import InMemorySocketFactory
from fastapi_canon.websockets import Disconnect
from fastapi_canon.websockets.testing import HandshakeRejected
from tests.fixtures.server import serve
from tests.fixtures.webrtc import Viewer
from tests.fixtures.webrtc_browser.app import app as tracker_app


def test_tracker_pairs_the_browser_with_its_source() -> None:
    origin = "http://127.0.0.1:8000"
    with TestClient(tracker_app, base_url=origin, headers={"origin": origin}) as client:
        assert client.get("/").headers["content-type"].startswith("text/html")
        with client.websocket_connect("ws://127.0.0.1:8000/source") as source:
            ticket = source.receive_json()
            assert ticket.startswith("/watch/")
            with client.websocket_connect("ws://127.0.0.1:8000" + ticket) as viewer:
                assert viewer.receive_json()["type"] == "session"


@dataclass(frozen=True, slots=True)
class User:
    tracker_id: int


class Denied(Exception):
    pass


@authenticated(denied=Error(error=Denied, status=401, code="not_signed_in"))
async def signed_in() -> User:
    return User(42)


async def test_viewer_admission_trickle_and_disconnect() -> None:
    viewer = Viewer()
    lifecycle: list[str] = []

    class Services(Provider):
        @provide(scope=Scope.REQUEST)
        async def access(self, user: User) -> AsyncIterator[int]:
            try:
                yield user.tracker_id
            finally:
                lifecycle.append("access_released")

        @provide(scope=Scope.SESSION)
        def subscription(self) -> Viewer:
            return viewer

    @gate(requires=signed_in)
    def owns_tracker(tracker_id: int, allowed: Inject[int]) -> bool:
        return tracker_id == allowed

    async def servers(user: Inject[User]) -> list[IceServer]:
        lifecycle.append("issued")
        return [
            IceServer(
                urls=(
                    "turn:relay.test:3478?transport=udp",
                    "turns:relay.test:443?transport=tcp",
                ),
                username=str(user.tracker_id),
                credential="temporary",
            )
        ]

    router = Router()

    @router.webrtc("/watch/{tracker_id}", video=Send(), requires=owns_tracker)
    async def watch(tracker_id: int, subscriber: Inject[Viewer]) -> AsyncIterator[Peer]:
        lifecycle.append(f"opened:{tracker_id}")
        try:
            yield subscriber
        finally:
            lifecycle.append("released")

    app = Application(
        features=[
            Feature(
                name="tracker",
                providers=[Services],
                routers=[router],
            )
        ],
        integrations=[WebRTC(ice_servers=servers)],
    ).build(FastAPI())

    async with asyncio.timeout(10), serve(app) as base:
        with pytest.raises(InvalidStatus) as denied:
            await connect(f"{base}/watch/7")
        assert denied.value.response.status_code == 403
        assert lifecycle == ["access_released"]
        async with connect(f"{base}/watch/42") as client:
            hello = json.loads(await client.recv())
            assert hello["video"] == "sendonly"
            assert hello["iceServers"] == [
                {
                    "username": "42",
                    "credential": "temporary",
                    "urls": [
                        "turn:relay.test:3478?transport=udp",
                        "turns:relay.test:443?transport=tcp",
                    ],
                }
            ]
            assert lifecycle[-3:] == ["issued", "access_released", "opened:42"]
            viewer.outgoing.put_nowait(IceCandidate(candidate="local", sdp_mid="0"))
            viewer.outgoing.put_nowait(Offer(sdp="tracker"))
            viewer.outgoing.put_nowait(IceComplete())
            assert json.loads(await client.recv()) == {
                "type": "offer",
                "sdp": "tracker",
            }
            assert json.loads(await client.recv()) == {
                "type": "candidate",
                "candidate": "local",
                "sdpMid": "0",
            }
            assert json.loads(await client.recv()) == {"type": "ice_complete"}
            await client.send(
                '{"type":"candidate","candidate":"remote","sdpMLineIndex":0}'
            )
            await client.send('{"type":"ice_complete"}')
            await client.send('{"type":"answer","sdp":"browser"}')
            assert await viewer.incoming.get() == Answer(sdp="browser")
            assert await viewer.incoming.get() == IceCandidate(
                candidate="remote", sdp_mline_index=0
            )
            assert await viewer.incoming.get() is None
            viewer.outgoing.put_nowait(ConnectionState.CONNECTED)
            assert json.loads(await client.recv()) == {
                "type": "state",
                "state": "connected",
            }
        await viewer.closed.wait()
    assert lifecycle[-1] == "released"


async def test_replaced_gates_admit_a_viewer() -> None:
    @gate(requires=signed_in)
    def owns_tracker(tracker_id: int, user: Inject[User]) -> bool:
        return tracker_id == user.tracker_id

    router = Router()

    @router.webrtc("/watch/{tracker_id}", video=Send(), requires=owns_tracker)
    async def watch(tracker_id: int) -> AsyncIterator[Peer]:
        yield Viewer()

    composition = Application(
        integrations=[WebRTC()], features=[Feature(name="tracker", routers=[router])]
    )
    app = composition.override(signed_in.returning(User(7))).build(FastAPI())
    async with asyncio.timeout(10), serve(app) as base:
        with pytest.raises(InvalidStatus) as denied:
            await connect(f"{base}/watch/42")
        assert denied.value.response.status_code == 403
        async with connect(f"{base}/watch/7") as client:
            assert json.loads(await client.recv())["type"] == "session"


@pytest.mark.parametrize(
    ("terminal", "code"),
    [(ConnectionState.CLOSED, 1000), (ConnectionState.FAILED, 1011)],
)
async def test_browser_offer_and_peer_shutdown(
    terminal: ConnectionState, code: int
) -> None:
    viewer = Viewer()

    router = Router()

    @router.webrtc("/audio", audio=Duplex(), offerer="browser")
    async def talk() -> AsyncIterator[Peer]:
        yield viewer

    feature = Feature(name="talk", routers=[router])
    app = Application(integrations=[WebRTC()], features=[feature]).build(FastAPI())
    async with (
        asyncio.timeout(10),
        serve(app) as base,
        connect(f"{base}/audio") as client,
    ):
        hello = json.loads(await client.recv())
        assert hello["type"] == "session"
        assert hello["offerer"] == "browser"
        assert hello["iceServers"] == []
        await client.send('{"type":"offer","sdp":"from browser"}')
        assert await viewer.incoming.get() == Offer(sdp="from browser")
        viewer.outgoing.put_nowait(Answer(sdp="from peer"))
        assert json.loads(await client.recv()) == {"type": "answer", "sdp": "from peer"}
        viewer.outgoing.put_nowait(terminal)
        assert json.loads(await client.recv())["state"] == terminal
        await client.wait_closed()
        assert client.close_code == code


@pytest.mark.parametrize(
    ("frame", "code"),
    [
        (b"media", 1003),
        ('{"type":"candidate","candidate":""}', 1002),
        ('{"type":"candidate","candidate":"missing target"}', 1002),
        ('{"type":"answer","sdp":"before offer"}', 1002),
        ('{"type":"state","state":"connected"}', 1002),
        pytest.param("x" * (128 * 1024 + 1), 1009, id="oversized"),
        (None, 1013),
    ],
)
async def test_invalid_signal_or_timeout_releases_viewer(
    frame: str | bytes | None, code: int
) -> None:
    released = asyncio.Event()
    viewer = Viewer()

    router = Router()

    @router.webrtc("/view", video=Send())
    async def watch() -> AsyncIterator[Peer]:
        try:
            yield viewer
        finally:
            released.set()

    app = Application(
        features=[Feature(name="tracker", routers=[router])],
        integrations=[WebRTC(connection_timeout_seconds=0.1 if frame is None else 5)],
    ).build(FastAPI())
    async with (
        asyncio.timeout(10),
        serve(app) as base,
        connect(f"{base}/view") as client,
    ):
        await client.recv()
        if frame is not None:
            await client.send(frame)
        with pytest.raises(ConnectionClosed):
            await client.recv()
        assert client.close_code == code
        await released.wait()


async def test_trickle_stops_at_end_of_candidates() -> None:
    viewer = Viewer()

    router = Router()

    @router.webrtc("/view", video=Send())
    async def watch() -> AsyncIterator[Peer]:
        yield viewer

    feature = Feature(name="tracker", routers=[router])
    app = Application(integrations=[WebRTC()], features=[feature]).build(FastAPI())
    async with (
        asyncio.timeout(10),
        serve(app) as base,
        connect(f"{base}/view") as client,
    ):
        await client.recv()
        await client.send('{"type":"ice_complete"}')
        await client.send('{"type":"candidate","candidate":"late","sdpMid":"0"}')
        await client.wait_closed()
        assert client.close_code == 1002
        assert viewer.incoming.empty()


async def test_declared_error_rejects_before_acceptance() -> None:
    router = Router()
    parent = Router(
        include=[router],
        prefix="/view",
        raises=[Error(error=Denied, status=409, code="busy")],
    )

    @router.webrtc("/{tracker}")
    async def watch(tracker: str) -> AsyncIterator[Peer]:
        if tracker == "busy":
            raise Denied("private tracker URL")
        yield Viewer()

    feature = Feature(name="tracker", routers=[parent])
    app = Application(integrations=[WebRTC()], features=[feature]).build(FastAPI())
    async with asyncio.timeout(10), serve(app) as base:
        with pytest.raises(InvalidStatus) as busy:
            await connect(f"{base}/view/busy")
        assert busy.value.response.status_code == 409
        body = busy.value.response.body
        assert body is not None
        assert json.loads(body)["code"] == "busy"
        assert b"private" not in body


async def test_browser_can_read_a_declared_worker_refusal_after_gates() -> None:
    protocol = Subprotocol("canon.webrtc.v1")
    router = Router()
    busy = Error(error=Denied, status=503, code="worker_busy")

    @gate()
    def allowed(tracker: str) -> bool:
        return tracker != "private"

    @router.webrtc("/view/{tracker}", requires=allowed, raises=[busy])
    async def watch(tracker: str) -> AsyncIterator[Peer]:
        if tracker == "busy":
            raise Denied("private tracker URL")
        yield Viewer()

    feature = Feature(name="tracker", routers=[router])
    app = Application(integrations=[WebRTC()], features=[feature]).build(FastAPI())
    async with asyncio.timeout(10), serve(app) as base:
        with pytest.raises(InvalidStatus) as denied:
            await connect(f"{base}/view/private", subprotocols=[protocol])
        assert denied.value.response.status_code == 403
        with pytest.raises(InvalidStatus) as ordinary:
            await connect(f"{base}/view/busy")
        assert ordinary.value.response.status_code == 503
        async with connect(f"{base}/view/busy", subprotocols=[protocol]) as client:
            assert client.subprotocol == protocol
            with pytest.raises(ConnectionClosed):
                await client.recv()
            assert (client.close_code, client.close_reason) == (1013, "worker_busy")
        async with connect(f"{base}/view/free", subprotocols=[protocol]) as client:
            assert client.subprotocol == protocol
            assert json.loads(await client.recv())["type"] == "session"


async def test_declared_error_after_acceptance_closes_with_its_code() -> None:
    router = Router()
    unavailable = Error(error=Denied, status=503, code="capture_unavailable")

    class FailedCapture(Viewer):
        async def set_remote_description(self, description: Offer | Answer) -> None:
            raise Denied("private engine error")

    @router.webrtc("/view", offerer="browser", raises=[unavailable])
    async def watch() -> AsyncIterator[Peer]:
        yield FailedCapture()

    feature = Feature(name="tracker", routers=[router])
    app = Application(integrations=[WebRTC()], features=[feature]).build(FastAPI())
    async with asyncio.timeout(5), InMemorySocketFactory(app) as connect:
        socket = await connect("/view")
        await socket.recv()
        await socket.send('{"type":"offer","sdp":"viewer"}')
        with pytest.raises(Disconnect):
            await socket.recv()
        assert (socket.close_code, socket.close_reason) == (1013, "capture_unavailable")


async def test_connected_viewer_cannot_outlive_its_credentials() -> None:
    viewer = Viewer()

    @authenticated(
        denied=Error(error=Denied, status=401, code="not_signed_in"),
        # smelt: ignore-next[tests/nondeterministic-data] -- The live socket must expire after admission and within the test deadline.
        expires_at=lambda user: time() + 2,
    )
    async def temporary_access() -> User:
        return User(42)

    router = Router()

    @router.webrtc("/view", video=Send(), requires=temporary_access)
    async def watch(user: Inject[User]) -> AsyncIterator[Peer]:
        viewer.outgoing.put_nowait(Offer(sdp=f"tracker-{user.tracker_id}"))
        yield viewer

    feature = Feature(name="tracker", routers=[router])
    app = Application(integrations=[WebRTC()], features=[feature]).build(FastAPI())
    async with (
        asyncio.timeout(10),
        serve(app) as base,
        connect(f"{base}/view") as client,
    ):
        await client.recv()
        assert json.loads(await client.recv())["sdp"] == "tracker-42"
        await client.send('{"type":"answer","sdp":"browser"}')
        assert await viewer.incoming.get() == Answer(sdp="browser")
        viewer.outgoing.put_nowait(ConnectionState.CONNECTED)
        assert json.loads(await client.recv())["state"] == "connected"
        await client.wait_closed()
        assert client.close_code == 1008
        assert client.close_reason == "credentials_expired"
        await viewer.closed.wait()


async def test_root_router_protects_and_prefixes_signaling() -> None:
    lifecycle: list[str] = []

    @authenticated(denied=Error(error=Denied, status=401, code="not_signed_in"))
    async def session_cookie(connection: HTTPConnection) -> User:
        if "cookie" not in connection.headers:
            raise Denied
        return User(int(connection.cookies["tracker"]))

    class Access(Provider):
        @provide(scope=Scope.REQUEST)
        async def owned(self, user: User) -> AsyncIterator[int]:
            yield user.tracker_id
            lifecycle.append("access_released")

    @gate()
    def owns_tracker(tracker_id: int, owned: Inject[int]) -> bool:
        return tracker_id == owned

    router = Router(prefix="/watch/{tracker_id}", requires=owns_tracker)

    @router.webrtc("/stream")
    async def watch(tracker_id: int, user: Inject[User]) -> AsyncIterator[Peer]:
        lifecycle.append(f"opened:{tracker_id}:{user.tracker_id}")
        yield Viewer()

    app = Application(
        integrations=[WebRTC()],
        router_factory=lambda: Router(prefix="/api/v1", requires=session_cookie),
        features=[
            Feature(
                name="tracker",
                providers=[Access],
                routers=[router],
            )
        ],
    ).build(FastAPI())

    signed_in = {"Cookie": "tracker=42"}
    async with asyncio.timeout(10), serve(app) as base:
        for path, headers, status in (
            ("/api/v1/watch/42/stream", {}, 401),
            ("/watch/42/stream", signed_in, 403),
            ("/api/v1/watch/7/stream", signed_in, 403),
        ):
            with pytest.raises(InvalidStatus) as rejected:
                await connect(base + path, additional_headers=headers)
            assert rejected.value.response.status_code == status
        lifecycle.clear()
        async with connect(
            f"{base}/api/v1/watch/42/stream", additional_headers=signed_in
        ) as client:
            assert json.loads(await client.recv())["type"] == "session"
    assert lifecycle == ["access_released", "opened:42:42"]


async def test_malformed_gate_input_rejects_before_credentials_and_subscription() -> (
    None
):
    effects: list[str] = []

    @gate()
    def can_view(tracker_id: int) -> bool:
        return tracker_id == 42

    def servers() -> list[IceServer]:
        effects.append("issued")
        return []

    router = Router()

    @router.webrtc("/watch/{tracker_id}", requires=can_view)
    async def watch(tracker_id: str) -> AsyncIterator[Peer]:
        effects.append(f"opened:{tracker_id}")
        yield Viewer()

    app = Application(
        features=[Feature(name="tracker", routers=[router])],
        integrations=[WebRTC(ice_servers=servers)],
    ).build(FastAPI())
    async with asyncio.timeout(10), serve(app) as base:
        with pytest.raises(InvalidStatus) as rejected:
            await connect(f"{base}/watch/private-token-123")
        denial = rejected.value.response
        assert denial.status_code == 422
        assert json.loads(denial.body)["code"] == "validation_error"
        assert b"private-token" not in denial.body
        assert effects == []
        async with connect(f"{base}/watch/42") as client:
            await client.recv()
        assert effects == ["issued", "opened:42"]


def test_malformed_session_input_rejects_before_credentials() -> None:
    effects: list[str] = []

    def servers() -> list[IceServer]:
        effects.append("issued")
        return []

    router = Router()

    @router.webrtc("/watch")
    async def watch(quality: int) -> AsyncIterator[Peer]:
        effects.append(f"opened:{quality}")
        yield Viewer()

    app = Application(
        features=[Feature(name="tracker", routers=[router])],
        integrations=[WebRTC(ice_servers=servers)],
    ).build(FastAPI())
    with TestClient(app) as client:
        with (
            pytest.raises(WebSocketDenialResponse) as rejected,
            client.websocket_connect("/watch?quality=high"),
        ):
            pass
        assert rejected.value.status_code == 422
        assert effects == []
        with client.websocket_connect("/watch?quality=2") as viewer:
            viewer.receive_json()
        assert effects == ["issued", "opened:2"]


def test_generator_cannot_reuse_a_released_request_service() -> None:
    class Access(Provider):
        @provide(scope=Scope.REQUEST)
        def tracker(self) -> int:
            return 42

    @gate()
    def can_view(tracker: Inject[int]) -> bool:
        return tracker == 42

    router = Router()

    @router.webrtc("/watch", requires=can_view)
    async def watch(tracker: Inject[int]) -> AsyncIterator[Peer]:
        yield Viewer()

    app = FastAPI()
    setup_dishka(make_async_container(Access()), app)
    Application(
        integrations=[WebRTC()], features=[Feature(name="tracker", routers=[router])]
    ).build(app)
    with (
        TestClient(app) as client,
        pytest.raises(NoFactoryError),
        client.websocket_connect("/watch"),
    ):
        pass


def test_generator_cannot_reuse_a_dependency_with_a_released_service() -> None:
    class Access(Provider):
        @provide(scope=Scope.REQUEST)
        def tracker(self) -> int:
            return 42

    def doubled(tracker: Inject[int]) -> int:
        return tracker * 2

    @gate()
    def can_view(value: Annotated[int, Depends(doubled)]) -> bool:
        return value == 84

    router = Router()

    @router.webrtc("/watch", requires=can_view)
    async def watch(value: Annotated[int, Depends(doubled)]) -> AsyncIterator[Peer]:
        yield Viewer()

    app = FastAPI()
    setup_dishka(make_async_container(Access()), app)
    Application(
        integrations=[WebRTC()], features=[Feature(name="tracker", routers=[router])]
    ).build(app)
    with (
        TestClient(app) as client,
        pytest.raises(NoFactoryError),
        client.websocket_connect("/watch"),
    ):
        pass


def test_invalid_ice_servers_do_not_expose_credentials() -> None:
    def servers() -> list[dict[str, str]]:
        return [{"urls": "relay.test", "username": "42", "credential": "temporary"}]

    router = Router()

    @router.webrtc("/watch")
    async def watch() -> AsyncIterator[Peer]:
        yield Viewer()

    app = Application(
        features=[Feature(name="tracker", routers=[router])],
        integrations=[WebRTC(ice_servers=servers)],  # type: ignore[arg-type]  # An application can return untyped dictionaries.
    ).build(FastAPI())
    with (
        TestClient(app) as client,
        pytest.raises(ValidationError, match="STUN or TURN") as invalid,
        client.websocket_connect("/watch"),
    ):
        pass
    assert "temporary" not in str(invalid.value)


def test_engine_timeout_is_reported_as_a_peer_failure() -> None:
    class UnreachableEngine(Viewer):
        async def set_remote_description(self, description: Offer | Answer) -> None:
            raise TimeoutError("engine unavailable")

    router = Router()

    @router.webrtc("/watch", offerer="browser")
    async def watch() -> AsyncIterator[Peer]:
        yield UnreachableEngine()

    feature = Feature(name="tracker", routers=[router])
    app = Application(integrations=[WebRTC()], features=[feature]).build(FastAPI())
    with (
        TestClient(app) as client,
        pytest.raises(TimeoutError, match="engine unavailable"),
        client.websocket_connect("/watch") as browser,
    ):
        browser.receive_json()
        browser.send_json({"type": "offer", "sdp": "browser"})
        assert browser.receive()["code"] == 1011


async def test_browser_leaving_during_a_peer_call_ends_the_session_normally() -> None:
    applying = asyncio.Event()
    left = asyncio.Event()
    completed = asyncio.Queue[str]()

    class BusyPeer(Viewer):
        async def set_remote_description(self, description: Offer | Answer) -> None:
            applying.set()
            await self.closed.wait()

        async def events(self) -> AsyncIterator[PeerEvent]:
            await left.wait()
            yield IceComplete()

    router = Router()

    @router.webrtc("/watch", offerer="browser")
    async def watch() -> AsyncIterator[Peer]:
        try:
            yield BusyPeer()
        except WebSocketDisconnect:
            completed.put_nowait("disconnected")
            raise
        completed.put_nowait("finished")

    feature = Feature(name="tracker", routers=[router])
    app = Application(integrations=[WebRTC()], features=[feature]).build(FastAPI())
    async with asyncio.timeout(10), serve(app) as base:
        async with connect(f"{base}/watch") as client:
            await client.recv()
            await client.send('{"type":"offer","sdp":"browser"}')
            await applying.wait()
        left.set()
        assert await completed.get() == "finished"


@pytest.mark.parametrize(
    ("stop", "code", "reason"),
    [("disconnect", 1000, ""), ("overflow", 1008, "candidate_limit")],
)
async def test_busy_ice_is_cancelled_and_the_backlog_discarded(
    stop: str, code: int, reason: str
) -> None:
    applied: list[IceCandidate | None] = []
    started = asyncio.Event()
    released = asyncio.Event()

    class BusyPeer(Viewer):
        async def add_ice_candidate(self, candidate: IceCandidate | None) -> None:
            applied.append(candidate)
            started.set()
            await asyncio.Event().wait()

    peer = BusyPeer()

    router = Router()

    @router.webrtc("/watch", offerer="browser")
    async def watch() -> AsyncIterator[Peer]:
        try:
            yield peer
        finally:
            released.set()

    app = Application(
        integrations=[WebRTC()], features=[Feature(name="tracker", routers=[router])]
    ).build(FastAPI())
    async with asyncio.timeout(3), InMemorySocketFactory(app) as connect:
        socket = await connect("/watch")
        await socket.recv()
        await socket.send('{"type":"offer","sdp":"browser"}')
        assert await peer.incoming.get() == Offer(sdp="browser")
        peer.outgoing.put_nowait(Answer(sdp="peer"))
        peer.outgoing.put_nowait(ConnectionState.CONNECTED)
        await socket.recv()
        assert json.loads(await socket.recv())["state"] == "connected"
        await socket.send('{"type":"candidate","candidate":"first","sdpMid":"0"}')
        await started.wait()
        if stop == "disconnect":
            await socket.send('{"type":"ice_complete"}')
            await socket.close()
        else:
            for _ in range(258):
                await socket.send(
                    '{"type":"candidate","candidate":"more","sdpMid":"0"}'
                )
        await released.wait()
        assert (socket.close_code, socket.close_reason) == (code, reason)
        assert peer.closed.is_set()
        assert applied == [IceCandidate(candidate="first", sdp_mid="0")]


async def test_connection_budget_starts_before_the_first_gate() -> None:
    cancelled = asyncio.Event()
    opened = asyncio.Event()

    @gate()
    async def authorize() -> bool:
        try:
            await asyncio.Event().wait()
            return True
        finally:
            cancelled.set()

    router = Router(requires=authorize)

    @router.webrtc("/watch")
    async def watch() -> AsyncIterator[Peer]:
        opened.set()
        yield Viewer()

    app = Application(
        features=[Feature(name="tracker", routers=[router])],
        integrations=[WebRTC(connection_timeout_seconds=0.1)],
    ).build(FastAPI())
    async with asyncio.timeout(3), InMemorySocketFactory(app) as connect:
        with pytest.raises(HandshakeRejected) as rejected:
            await connect("/watch")
        assert rejected.value.status_code == 503
        assert cancelled.is_set()
        assert not opened.is_set()


def _blocking_ice_provider(cancelled: asyncio.Event) -> FastAPI:
    async def servers() -> list[IceServer]:
        try:
            await asyncio.Event().wait()
            return []
        finally:
            cancelled.set()

    router = Router()

    @router.webrtc("/watch")
    async def watch() -> AsyncIterator[Peer]:
        yield Viewer()

    return Application(
        features=[Feature(name="tracker", routers=[router])],
        integrations=[WebRTC(ice_servers=servers, connection_timeout_seconds=0.1)],
    ).build(FastAPI())


async def test_ice_provider_cannot_hold_the_handshake_open() -> None:
    cancelled = asyncio.Event()
    async with (
        asyncio.timeout(3),
        InMemorySocketFactory(_blocking_ice_provider(cancelled)) as connect,
    ):
        with pytest.raises(HandshakeRejected) as rejected:
            await connect("/watch")
        assert rejected.value.status_code == 503
        assert cancelled.is_set()


async def test_browser_receives_an_ice_provider_timeout() -> None:
    cancelled = asyncio.Event()
    async with (
        asyncio.timeout(3),
        InMemorySocketFactory(_blocking_ice_provider(cancelled)) as connect,
    ):
        socket = await connect("/watch", subprotocols=["canon.webrtc.v1"])
        with pytest.raises(Disconnect):
            await socket.recv()
        assert (socket.close_code, socket.close_reason) == (1013, "connection_timeout")
        assert cancelled.is_set()


def _delayed_watch(peer: Viewer) -> FastAPI:
    router = Router()

    @router.webrtc("/watch", offerer="browser")
    async def watch() -> AsyncIterator[Peer]:
        await asyncio.sleep(0.35)
        yield peer

    return Application(
        features=[Feature(name="tracker", routers=[router])],
        integrations=[WebRTC(connection_timeout_seconds=0.6)],
    ).build(FastAPI())


async def test_negotiation_uses_remaining_setup_budget() -> None:
    async with (
        asyncio.timeout(3),
        InMemorySocketFactory(_delayed_watch(Viewer())) as connect,
    ):
        socket = await connect("/watch")
        await socket.recv()
        async with asyncio.timeout(0.45):
            with pytest.raises(Disconnect):
                await socket.recv()
        assert (socket.close_code, socket.close_reason) == (1013, "connection_timeout")


async def test_recovery_gets_a_fresh_connection_timeout() -> None:
    peer = Viewer()
    async with (
        asyncio.timeout(3),
        InMemorySocketFactory(_delayed_watch(peer)) as connect,
    ):
        socket = await connect("/watch")
        await socket.recv()
        await socket.send('{"type":"offer","sdp":"browser"}')
        assert await peer.incoming.get() == Offer(sdp="browser")
        peer.outgoing.put_nowait(Answer(sdp="peer"))
        peer.outgoing.put_nowait(ConnectionState.CONNECTED)
        peer.outgoing.put_nowait(ConnectionState.DISCONNECTED)
        await socket.recv()
        assert json.loads(await socket.recv())["state"] == "connected"
        assert json.loads(await socket.recv())["state"] == "disconnected"
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.4):
                await socket.recv()
        with pytest.raises(Disconnect):
            await socket.recv()
        assert (socket.close_code, socket.close_reason) == (1013, "connection_timeout")


def test_root_dependencies_can_use_request_services() -> None:
    audited: list[int] = []

    class Access(Provider):
        @provide(scope=Scope.REQUEST)
        def tracker(self) -> int:
            return 42

    async def audit(tracker: Inject[int]) -> None:
        audited.append(tracker)

    router = Router()

    @router.webrtc("/watch")
    async def watch() -> AsyncIterator[Peer]:
        yield Viewer()

    app = Application(
        integrations=[WebRTC()],
        router_factory=lambda: Router(dependencies=[Depends(audit)]),
        features=[
            Feature(
                name="tracker",
                providers=[Access],
                routers=[router],
            )
        ],
    ).build(FastAPI())
    with TestClient(app) as client, client.websocket_connect("/watch") as browser:
        assert browser.receive_json()["type"] == "session"
    assert audited == [42]


def test_client_can_leave_repeatedly_without_cancellation_errors() -> None:
    released: list[int] = []

    router = Router()

    @router.webrtc("/watch/{attempt}")
    async def watch(attempt: int) -> AsyncIterator[Peer]:
        try:
            yield Viewer()
        finally:
            released.append(attempt)

    feature = Feature(name="tracker", routers=[router])
    app = Application(integrations=[WebRTC()], features=[feature]).build(FastAPI())
    attempts = list(range(30))
    with TestClient(app) as client:
        for attempt in attempts:
            with client.websocket_connect(f"/watch/{attempt}") as browser:
                assert browser.receive_json()["type"] == "session"
    assert released == attempts
