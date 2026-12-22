import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, WebSocketException
from fastapi.responses import FileResponse
from pydantic import TypeAdapter

from fastapi_canon import Composition, Feature, gate
from fastapi_canon.integrations import FeatureIntegrations
from fastapi_canon.integrations.webrtc import (
    Answer,
    IceCandidate,
    IceComplete,
    Offer,
    Peer,
    PeerEvent,
    webrtc,
)

_EVENT_ADAPTER = TypeAdapter(PeerEvent)
_CLAIM_TIMEOUT_SECONDS = 10
app = FastAPI()


class TrackerPeer:
    def __init__(self, source: WebSocket) -> None:
        self._source = source
        self.claimed = asyncio.Event()
        self.released = asyncio.Event()

    async def set_remote_description(self, description: Offer | Answer) -> None:
        await self._source.send_text(description.model_dump_json())

    async def add_ice_candidate(self, candidate: IceCandidate | None) -> None:
        event = IceComplete() if candidate is None else candidate
        await self._source.send_text(event.model_dump_json(by_alias=True))

    async def events(self) -> AsyncIterator[PeerEvent]:
        async for message in self._source.iter_text():
            yield _EVENT_ADAPTER.validate_json(message)


_waiting: dict[UUID, TrackerPeer] = {}


@gate
def local_page(socket: WebSocket) -> bool:
    return _local_origin(socket)


@webrtc("/watch/{ticket}", video="sendonly", requires=local_page)
async def watch(ticket: UUID) -> AsyncIterator[Peer]:
    peer = _waiting.pop(ticket, None)
    if peer is None:
        raise WebSocketException(1008)
    peer.claimed.set()
    try:
        yield peer
    finally:
        peer.released.set()


@app.websocket("/source")
async def source(socket: WebSocket) -> None:
    if not _local_origin(socket):
        raise WebSocketException(1008)
    await socket.accept()
    ticket = uuid4()
    peer = TrackerPeer(socket)
    _waiting[ticket] = peer
    try:
        await socket.send_text(f"/watch/{ticket}")
        async with asyncio.timeout(_CLAIM_TIMEOUT_SECONDS):
            await peer.claimed.wait()
        await peer.released.wait()
    except TimeoutError:
        with suppress(WebSocketDisconnect):
            await socket.close(1008)
    finally:
        _waiting.pop(ticket, None)


@app.get("/", include_in_schema=False)
async def page() -> FileResponse:
    return FileResponse(Path(__file__).with_name("index.html"))


trackers = Feature(name="trackers", integrations=FeatureIntegrations(webrtc=[watch]))
composition = Composition(features=[trackers])
composition.build(app)


def _local_origin(socket: WebSocket) -> bool:
    return socket.headers.get("origin") == f"http://127.0.0.1:{socket.url.port}"
