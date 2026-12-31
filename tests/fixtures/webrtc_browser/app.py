import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import FastAPI, WebSocketException
from fastapi.responses import FileResponse
from starlette.requests import HTTPConnection

from fastapi_canon import Application, Feature, Inject, Router, gate
from fastapi_canon.integrations.webrtc import (
    Answer,
    IceCandidate,
    IceComplete,
    Offer,
    Peer,
    PeerEvent,
    Send,
    WebRTC,
)
from fastapi_canon.websockets import ConnectionClose, Socket

_CLAIM_TIMEOUT_SECONDS = 10
app = FastAPI()
router = Router(namespace="trackers")


type TrackerSocket = Socket[
    PeerEvent, str | Offer | Answer | IceCandidate | IceComplete
]


class TrackerPeer:
    def __init__(self, source: TrackerSocket) -> None:
        self._source = source
        self.claimed = asyncio.Event()
        self.released = asyncio.Event()

    async def set_remote_description(self, description: Offer | Answer) -> None:
        await self._source.send(description)

    async def add_ice_candidate(self, candidate: IceCandidate | None) -> None:
        await self._source.send(IceComplete() if candidate is None else candidate)

    async def events(self) -> AsyncIterator[PeerEvent]:
        async for event in self._source:
            yield event


_waiting: dict[UUID, TrackerPeer] = {}


@gate()
def trusted_origin(connection: HTTPConnection) -> bool:
    origin = f"http://127.0.0.1:{connection.url.port}"
    return connection.headers.get("origin") == origin


@router.webrtc("/watch/{ticket}", video=Send(), requires=trusted_origin)
async def watch(ticket: UUID) -> AsyncIterator[Peer]:
    peer = _waiting.pop(ticket, None)
    if peer is None:
        raise WebSocketException(1008)
    peer.claimed.set()
    try:
        yield peer
    finally:
        peer.released.set()


@router.socket("/source", requires=trusted_origin)
async def source(socket: Inject[TrackerSocket]) -> None:
    ticket = uuid4()
    peer = TrackerPeer(socket)
    _waiting[ticket] = peer
    try:
        await socket.send(f"/watch/{ticket}")
        async with asyncio.timeout(_CLAIM_TIMEOUT_SECONDS):
            await peer.claimed.wait()
        await peer.released.wait()
    except TimeoutError:
        await socket.close(ConnectionClose.POLICY_VIOLATION)
    finally:
        _waiting.pop(ticket, None)


@app.get("/", include_in_schema=False)
async def page() -> FileResponse:
    return FileResponse(Path(__file__).with_name("index.html"))


trackers = Feature(name="trackers", routers=[router])
composition = Application(integrations=[WebRTC()], features=[trackers])
composition.build(app)
