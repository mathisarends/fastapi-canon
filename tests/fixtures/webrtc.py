"""A queue-backed WebRTC peer for signaling tests."""

import asyncio
from collections.abc import AsyncIterator

from fastapi_canon.integrations.webrtc import Answer, IceCandidate, Offer, PeerEvent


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
