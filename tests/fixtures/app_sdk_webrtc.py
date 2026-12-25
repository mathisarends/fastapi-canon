from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import FastAPI, Query

from fastapi_canon import Composition, Feature, Router
from fastapi_canon.integrations.webrtc import Peer

sessions = Router(namespace="sessions")
cameras = Router(namespace="cameras")


@sessions.webrtc("/sessions/{session_id}/video", offerer="browser", video="sendonly")
async def video(session_id: str) -> AsyncIterator[Peer]:
    for peer in tuple[Peer, ...]():
        yield peer


@cameras.webrtc("/cameras/{camera_id}", video="sendrecv")
async def watch(
    camera_id: int,
    quality: Literal["sd", "hd"],
    tags: Annotated[list[str] | None, Query(alias="tag")] = None,
) -> AsyncIterator[Peer]:
    for peer in tuple[Peer, ...]():
        yield peer


@cameras.webrtc("/radio", audio="sendonly")
async def listen() -> AsyncIterator[Peer]:
    for peer in tuple[Peer, ...]():
        yield peer


app = Composition(
    prefix="/api/v1",
    features=[
        Feature(name="video_sessions", routers=[sessions]),
        Feature(name="equipment", routers=[cameras]),
    ],
).build(FastAPI())
