import asyncio
from collections.abc import AsyncIterator
from typing import Literal

import pytest
from fastapi import FastAPI, WebSocketException
from websockets.asyncio.client import connect as open_websocket

from fastapi_canon import Composition, Error, Feature, Router
from fastapi_canon.integrations import IceServer, Peer, WebRTC
from fastapi_canon.integrations.webrtc import (
    Answer,
    ConnectionState,
    IceCandidate,
    IceComplete,
    Offer,
    PeerEvent,
    signaling_peer,
)
from fastapi_canon.testing import InMemorySocketFactory
from fastapi_canon.websockets import Disconnect
from fastapi_canon.websockets.testing import HandshakeRejected
from tests.fixtures.server import serve
from tests.fixtures.webrtc import Viewer

_SERVERS = (
    IceServer(urls="stun:relay.test:3478"),
    IceServer(urls="turn:relay.test:3478", username="42", credential="temporary"),
)


class EndingViewer(Viewer):
    def __init__(self, error: WebSocketException | None) -> None:
        super().__init__()
        self._error = error

    async def events(self) -> AsyncIterator[PeerEvent]:
        yield Offer(sdp="tracker")
        if self._error is not None:
            raise self._error


def _tracker(
    viewer: Viewer,
    *,
    offerer: Literal["peer", "browser"] = "peer",
    timeout_seconds: float = 10,
) -> FastAPI:
    router = Router()

    @router.webrtc("/watch/{tracker_id}", video="sendonly", offerer=offerer)
    async def watch(tracker_id: int) -> AsyncIterator[Peer]:
        yield viewer

    return Composition(
        features=[Feature(name="tracker", routers=[router])],
        webrtc=WebRTC(ice_servers=_SERVERS, connection_timeout_seconds=timeout_seconds),
    ).build(FastAPI())


async def test_route_exchanges_signals_in_process() -> None:
    viewer = Viewer()
    async with asyncio.timeout(10), InMemorySocketFactory(_tracker(viewer)) as connect:
        socket = await connect("/watch/42")
        peer = await signaling_peer(send=socket.send, receive=socket.recv)
        assert peer.ice_servers == _SERVERS
        events = peer.events()

        viewer.outgoing.put_nowait(Offer(sdp="tracker"))
        viewer.outgoing.put_nowait(IceCandidate(candidate="local", sdp_mid="0"))
        viewer.outgoing.put_nowait(IceComplete())
        assert await anext(events) == Offer(sdp="tracker")
        assert await anext(events) == IceCandidate(candidate="local", sdp_mid="0")
        assert await anext(events) == IceComplete()

        await peer.set_remote_description(Answer(sdp="browser"))
        await peer.add_ice_candidate(
            IceCandidate(candidate="remote", sdp_mline_index=0)
        )
        await peer.add_ice_candidate(None)
        assert await viewer.incoming.get() == Answer(sdp="browser")
        assert await viewer.incoming.get() == IceCandidate(
            candidate="remote", sdp_mline_index=0
        )
        assert await viewer.incoming.get() is None

        viewer.outgoing.put_nowait(ConnectionState.CONNECTED)
        viewer.outgoing.put_nowait(ConnectionState.CLOSED)
        assert [event async for event in events] == [
            ConnectionState.CONNECTED,
            ConnectionState.CLOSED,
        ]
        await viewer.closed.wait()


async def test_peer_relays_between_two_endpoints() -> None:
    tracker = Viewer()
    worker = _tracker(tracker, offerer="browser")

    router = Router()

    @router.webrtc("/view", video="sendonly", offerer="browser")
    async def view() -> AsyncIterator[Peer]:
        async with InMemorySocketFactory(worker) as connect:
            upstream = await connect("/watch/42")
            yield await signaling_peer(send=upstream.send, receive=upstream.recv)

    relay = Composition(features=[Feature(name="viewer", routers=[router])]).build(
        FastAPI()
    )
    async with asyncio.timeout(10), InMemorySocketFactory(relay) as connect:
        socket = await connect("/view")
        browser = await signaling_peer(send=socket.send, receive=socket.recv)
        assert browser.ice_servers == ()
        events = browser.events()

        await browser.set_remote_description(Offer(sdp="browser"))
        await browser.add_ice_candidate(IceCandidate(candidate="remote", sdp_mid="0"))
        assert await tracker.incoming.get() == Offer(sdp="browser")
        assert await tracker.incoming.get() == IceCandidate(
            candidate="remote", sdp_mid="0"
        )

        tracker.outgoing.put_nowait(Answer(sdp="tracker"))
        tracker.outgoing.put_nowait(ConnectionState.CONNECTED)
        tracker.outgoing.put_nowait(ConnectionState.FAILED)
        assert [event async for event in events] == [
            Answer(sdp="tracker"),
            ConnectionState.CONNECTED,
            ConnectionState.FAILED,
        ]
        with pytest.raises(Disconnect):
            await socket.recv()
        await tracker.closed.wait()
    assert (socket.close_code, socket.close_reason) == (1011, "connection_failed")


@pytest.mark.parametrize("mismatch", ["offerer", "video", "audio"])
async def test_relay_rejects_an_incompatible_worker_before_accept(
    mismatch: str,
) -> None:
    worker = _tracker(Viewer())
    released = asyncio.Event()

    router = Router()

    @router.webrtc(
        "/view",
        offerer="browser" if mismatch == "offerer" else "peer",
        audio="sendonly" if mismatch == "audio" else "inactive",
        video="recvonly" if mismatch == "video" else "sendonly",
    )
    async def view() -> AsyncIterator[Peer]:
        try:
            async with InMemorySocketFactory(worker) as connect:
                upstream = await connect("/watch/42")
                yield await signaling_peer(send=upstream.send, receive=upstream.recv)
        finally:
            released.set()

    relay = Composition(features=[Feature(name="viewer", routers=[router])]).build(
        FastAPI()
    )
    async with asyncio.timeout(5), InMemorySocketFactory(relay) as connect:
        with pytest.raises(HandshakeRejected) as rejected:
            await connect("/view")
        assert rejected.value.status_code == 502
        assert not connect.sockets[0].accepted
        await released.wait()


async def test_refused_signal_closes_the_transport() -> None:
    viewer = Viewer()
    async with asyncio.timeout(10), InMemorySocketFactory(_tracker(viewer)) as connect:
        socket = await connect("/watch/42")
        peer = await signaling_peer(send=socket.send, receive=socket.recv)

        await peer.set_remote_description(Answer(sdp="before offer"))
        with pytest.raises(WebSocketException) as refused:
            await anext(peer.events())
    assert (refused.value.code, refused.value.reason) == (1002, "answer_before_offer")
    assert viewer.incoming.empty()


@pytest.mark.parametrize(
    ("viewer", "code", "reason"),
    [
        pytest.param(EndingViewer(None), 1000, "", id="finished"),
        pytest.param(
            EndingViewer(WebSocketException(1000, "capture_ended")),
            1000,
            "capture_ended",
            id="finished-with-reason",
        ),
        pytest.param(
            EndingViewer(WebSocketException(1001, "worker_shutdown")),
            1001,
            "worker_shutdown",
            id="shutdown",
        ),
        pytest.param(
            EndingViewer(WebSocketException(1008, "credentials_expired")),
            1008,
            "credentials_expired",
            id="expired",
        ),
        pytest.param(Viewer(), 1013, "connection_timeout", id="timeout"),
    ],
)
async def test_relay_passes_on_how_the_upstream_session_ended(
    viewer: Viewer, code: int, reason: str
) -> None:
    async with (
        asyncio.timeout(10),
        serve(_tracker(viewer, timeout_seconds=0.5)) as worker,
    ):
        router = Router()

        @router.webrtc("/view", video="sendonly")
        async def view() -> AsyncIterator[Peer]:
            async with open_websocket(f"{worker}/watch/42") as upstream:
                yield await signaling_peer(send=upstream.send, receive=upstream.recv)

        feature = Feature(name="viewer", routers=[router])
        relay = Composition(features=[feature]).build(FastAPI())
        async with InMemorySocketFactory(relay) as connect:
            socket = await connect("/view")
            with pytest.raises(Disconnect):
                while True:
                    await socket.recv()
    assert (socket.close_code, socket.close_reason) == (code, reason)


async def test_silent_upstream_rejects_the_viewer_after_the_connection_timeout() -> (
    None
):
    released = asyncio.Event()

    async def send(message: str) -> None:
        raise AssertionError(f"Unexpected signal: {message}")

    async def receive() -> str:
        await asyncio.Event().wait()
        return ""

    router = Router()

    @router.webrtc("/view", video="sendonly")
    async def view() -> AsyncIterator[Peer]:
        try:
            yield await signaling_peer(send=send, receive=receive)
        finally:
            released.set()

    relay = Composition(
        features=[Feature(name="viewer", routers=[router])],
        webrtc=WebRTC(connection_timeout_seconds=0.1),
    ).build(FastAPI())
    async with asyncio.timeout(5), InMemorySocketFactory(relay) as connect:
        with pytest.raises(HandshakeRejected) as rejected:
            await connect("/view")
    assert (rejected.value.status_code, rejected.value.close_code) == (503, 1013)
    assert released.is_set()


async def test_declared_timeout_keeps_its_own_status() -> None:
    busy = Error(error=TimeoutError, status=504, code="worker_busy")

    router = Router()

    @router.webrtc("/view", raises=[busy])
    async def view(*, full: bool = True) -> AsyncIterator[Peer]:
        if full:
            raise TimeoutError
        yield Viewer()

    feature = Feature(name="viewer", routers=[router])
    app = Composition(features=[feature]).build(FastAPI())
    async with asyncio.timeout(5), InMemorySocketFactory(app) as connect:
        with pytest.raises(HandshakeRejected) as rejected:
            await connect("/view")
    assert rejected.value.status_code == 504
    assert rejected.value.problem is not None
    assert rejected.value.problem.code == "worker_busy"
