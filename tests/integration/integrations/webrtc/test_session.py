import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from time import time

import pytest
from dishka import Provider, Scope, provide
from fastapi import FastAPI
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from fastapi_canon import Composition, Error, Feature, Inject, authenticated, gate
from fastapi_canon.integrations.webrtc import (
    Answer,
    ConnectionState,
    IceCandidate,
    IceComplete,
    IceServer,
    Offer,
    Peer,
    PeerEvent,
    WebRTC,
    session,
)
from tests.fixtures.server import serve


class Viewer:
    def __init__(self) -> None:
        self.outgoing = asyncio.Queue[PeerEvent]()
        self.incoming = asyncio.Queue[Offer | Answer | IceCandidate | None]()
        self.closed = asyncio.Event()

    async def set_remote_description(self, description: Offer | Answer) -> None:
        self.incoming.put_nowait(description)

    async def add_ice_candidate(self, candidate: IceCandidate | None) -> None:
        self.incoming.put_nowait(candidate)

    async def events(self) -> AsyncIterator[PeerEvent]:
        try:
            while True:
                yield await self.outgoing.get()
        finally:
            self.closed.set()


@dataclass(frozen=True, slots=True)
class User:
    tracker_id: int


class Denied(Exception):
    pass


@authenticated(error=Error(error=Denied, status=401, code="not_signed_in"))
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

    @session("/watch/{tracker_id}", video="sendonly", requires=owns_tracker)
    async def watch(tracker_id: int, subscriber: Inject[Viewer]) -> AsyncIterator[Peer]:
        lifecycle.append(f"opened:{tracker_id}")
        try:
            yield subscriber
        finally:
            lifecycle.append("released")

    app = Composition(
        features=[Feature(name="tracker", providers=[Services], integrations=[watch])],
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


@pytest.mark.parametrize(
    ("terminal", "code"),
    [(ConnectionState.CLOSED, 1000), (ConnectionState.FAILED, 1011)],
)
async def test_browser_offer_and_peer_shutdown(
    terminal: ConnectionState, code: int
) -> None:
    viewer = Viewer()

    @session("/audio", audio="sendrecv", offerer="browser")
    async def talk() -> AsyncIterator[Peer]:
        yield viewer

    app = Composition(
        features=[Feature(name="talk", integrations=[talk])],
        integrations=[WebRTC()],
    ).build(FastAPI())
    async with (
        asyncio.timeout(10),
        serve(app) as base,
        connect(f"{base}/audio") as client,
    ):
        assert json.loads(await client.recv())["offerer"] == "browser"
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

    @session("/view", video="sendonly")
    async def watch() -> AsyncIterator[Peer]:
        try:
            yield viewer
        finally:
            released.set()

    app = Composition(
        features=[Feature(name="tracker", integrations=[watch])],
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

    @session("/view", video="sendonly")
    async def watch() -> AsyncIterator[Peer]:
        yield viewer

    app = Composition(
        features=[Feature(name="tracker", integrations=[watch])],
        integrations=[WebRTC()],
    ).build(FastAPI())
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
    @session("/view/{tracker}", raises=[Error(error=Denied, status=409, code="busy")])
    async def watch(tracker: str) -> AsyncIterator[Peer]:
        if tracker == "busy":
            raise Denied("private tracker URL")
        yield Viewer()

    app = Composition(
        features=[Feature(name="tracker", integrations=[watch])],
        integrations=[WebRTC()],
    ).build(FastAPI())
    async with asyncio.timeout(10), serve(app) as base:
        with pytest.raises(InvalidStatus) as busy:
            await connect(f"{base}/view/busy")
        assert busy.value.response.status_code == 409
        assert not busy.value.response.body


async def test_connected_viewer_cannot_outlive_its_credentials() -> None:
    viewer = Viewer()

    @authenticated(
        error=Error(error=Denied, status=401, code="not_signed_in"),
        # smelt: ignore-next[tests/nondeterministic-data] -- The live socket must expire after admission and within the test deadline.
        expires_at=lambda user: time() + 2,
    )
    async def temporary_access() -> User:
        return User(42)

    @session("/view", video="sendonly", requires=temporary_access)
    async def watch(user: Inject[User]) -> AsyncIterator[Peer]:
        viewer.outgoing.put_nowait(Offer(sdp=f"tracker-{user.tracker_id}"))
        yield viewer

    app = Composition(
        features=[Feature(name="tracker", integrations=[watch])],
        integrations=[WebRTC()],
    ).build(FastAPI())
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
