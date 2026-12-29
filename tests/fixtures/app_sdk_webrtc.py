from collections.abc import AsyncIterator
from typing import Annotated, Literal, NewType

from fastapi import FastAPI, Query

from fastapi_canon import Composition, Error, Feature, Router, public
from fastapi_canon.integrations import Peer
from fastapi_canon.integrations.webrtc import (
    Answer,
    ConnectionState,
    Duplex,
    Offer,
    Receive,
    Send,
)
from tests.fixtures.webrtc import Viewer

sessions = Router(requires=public, namespace="sessions")
cameras = Router(requires=public, namespace="cameras")
CameraId = NewType("CameraId", int)


class VideoUnavailable(Exception):
    pass


UNAVAILABLE = Error(error=VideoUnavailable, status=503, code="video_unavailable")


class VideoPeer(Viewer):
    async def set_remote_description(self, description: Offer | Answer) -> None:
        self.outgoing.put_nowait(Answer(sdp=description.sdp))
        self.outgoing.put_nowait(ConnectionState.CONNECTED)


@sessions.webrtc(
    "/sessions/{session_id}/video",
    offerer="browser",
    renegotiation=True,
    video=Send(),
    raises=[UNAVAILABLE],
)
async def video(session_id: str) -> AsyncIterator[Peer]:
    if session_id == "busy":
        raise VideoUnavailable
    yield VideoPeer()


@cameras.webrtc("/cameras/{camera_id}", video=Duplex(), renegotiation=True)
async def watch(
    camera_id: CameraId,
    quality: Literal["sd", "hd"],
    tags: Annotated[list[str] | None, Query(alias="tag")] = None,
) -> AsyncIterator[Peer]:
    viewer = Viewer()
    viewer.outgoing.put_nowait(Offer(sdp=f"{camera_id} {quality} {tags}"))
    yield viewer


@cameras.webrtc("/radio", audio=Send())
async def listen() -> AsyncIterator[Peer]:
    yield Viewer()


@cameras.webrtc("/upload", video=Receive(), offerer="browser")
async def upload() -> AsyncIterator[Peer]:
    yield Viewer()


@cameras.webrtc(
    "/talk", audio=Receive(), video=Duplex(), offerer="browser", renegotiation=True
)
async def talk() -> AsyncIterator[Peer]:
    yield Viewer()


app = Composition(
    prefix="/api/v1",
    features=[
        Feature(name="video_sessions", routers=[sessions]),
        Feature(name="equipment", routers=[cameras]),
    ],
).build(FastAPI())
