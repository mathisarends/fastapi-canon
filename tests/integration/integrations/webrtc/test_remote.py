import asyncio
from collections.abc import AsyncIterator
from typing import Literal

import pytest
from fastapi import FastAPI

from fastapi_canon import Composition, Feature
from fastapi_canon.integrations.webrtc import (
    Answer,
    ConnectionState,
    IceCandidate,
    IceComplete,
    IceServer,
    Offer,
    Peer,
    WebRTC,
    signaling_peer,
    webrtc,
)
from fastapi_canon.websockets.connection import Disconnect
from fastapi_canon.websockets.testing import InMemorySocketFactory
from tests.fixtures.webrtc import Viewer

_SERVERS = (
    IceServer(urls="stun:relay.test:3478"),
    IceServer(urls="turn:relay.test:3478", username="42", credential="temporary"),
)


def _tracker(
    viewer: Viewer, *, offerer: Literal["peer", "browser"] = "peer"
) -> FastAPI:
    @webrtc("/watch/{tracker_id}", video="sendonly", offerer=offerer)
    async def watch(tracker_id: int) -> AsyncIterator[Peer]:
        yield viewer

    return Composition(
        features=[Feature(name="tracker", webrtc=[watch])],
        webrtc=WebRTC(ice_servers=_SERVERS),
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

    @webrtc("/view", video="sendonly", offerer="browser")
    async def view() -> AsyncIterator[Peer]:
        async with InMemorySocketFactory(worker) as connect:
            upstream = await connect("/watch/42")
            yield await signaling_peer(send=upstream.send, receive=upstream.recv)

    relay = Composition(features=[Feature(name="viewer", webrtc=[view])]).build(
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


async def test_refused_signal_closes_the_transport() -> None:
    viewer = Viewer()
    async with asyncio.timeout(10), InMemorySocketFactory(_tracker(viewer)) as connect:
        socket = await connect("/watch/42")
        peer = await signaling_peer(send=socket.send, receive=socket.recv)

        await peer.set_remote_description(Answer(sdp="before offer"))
        with pytest.raises(Disconnect):
            await anext(peer.events())
    assert (socket.close_code, socket.close_reason) == (1002, "answer_before_offer")
    assert viewer.incoming.empty()
